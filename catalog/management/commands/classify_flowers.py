"""
Management command: classify_flowers

Looks at every Product with kind=flower that has no Flower FK set,
groups them by their raw invoice name, and sends them in one Claude
batch call to get a structured classification proposal.

Usage:
    python manage.py classify_flowers
    python manage.py classify_flowers --overwrite   # re-classify already-proposed names
"""

import json

import anthropic
from django.conf import settings
from django.core.management.base import BaseCommand
from pydantic import BaseModel

from catalog.models import FlowerClassificationProposal, Product


SYSTEM = """You are a professional florist with deep knowledge of the wholesale flower trade.
Given a list of raw product names from flower invoices, classify each one into a structured
flower record. Use standard florist industry terminology.

For each name return:
- category: broad flower family (e.g. "Rose", "Tulip", "Lisianthus", "Eucalyptus", "Fern")
- variety: specific variety or cultivar within that category (e.g. "Garden Rose", "Parrot",
  "Echo", "Silver Dollar"). If no variety is distinguishable, repeat the category name.
- color: primary color(s) as simple words (e.g. "White", "Hot Pink", "Peach Coral",
  "Red & White Bi-Color"). Use title case.
- type: one of "stem", "branch", "plant", "bunch"
- design_category: one of "focal" (showy stars like roses, peonies), "filler" (texture/mass
  like wax flower, statice, spray roses), "line" (tall vertical elements like snapdragons,
  gladiolus, liatris), "greenery" (foliage, eucalyptus, fern, ruscus)
- scientific_name: Latin binomial if known, else empty string
- reference_url: Wikipedia URL for this flower if one exists, else empty string
- notes: any caveats or low-confidence flags (brief)

If a name is clearly NOT a flower (e.g. "VASE", "RIBBON", "TAPE") return null for that entry.
"""


class _Proposal(BaseModel):
    raw_name: str
    category: str
    variety: str
    color: str
    type: str
    design_category: str
    scientific_name: str
    reference_url: str
    notes: str


class _Response(BaseModel):
    classifications: list[_Proposal | None]


class Command(BaseCommand):
    help = "Classify unlinked flower products via Claude and store proposals for review"

    def add_arguments(self, parser):
        parser.add_argument(
            "--overwrite",
            action="store_true",
            help="Re-classify names that already have a pending proposal",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Max number of distinct names to classify in this run",
        )

    def handle(self, *args, **options):
        overwrite = options["overwrite"]
        limit = options["limit"]

        # Gather distinct raw names from flower products with no flower FK
        products = Product.objects.filter(kind=Product.KIND_FLOWER, flower__isnull=True)
        if not products.exists():
            self.stdout.write("No unlinked flower products found.")
            return

        # Group products by normalised name
        name_to_products: dict[str, list[Product]] = {}
        for p in products:
            name_to_products.setdefault(p.name, []).append(p)

        if not overwrite:
            existing = set(
                FlowerClassificationProposal.objects.filter(
                    status=FlowerClassificationProposal.STATUS_PENDING
                ).values_list("raw_name", flat=True)
            )
            name_to_products = {n: ps for n, ps in name_to_products.items() if n not in existing}

        if not name_to_products:
            self.stdout.write("All names already have pending proposals. Use --overwrite to redo.")
            return

        if limit:
            name_to_products = dict(list(name_to_products.items())[:limit])

        names = list(name_to_products.keys())
        total_remaining = Product.objects.filter(kind=Product.KIND_FLOWER, flower__isnull=True).values("name").distinct().count()
        self.stdout.write(f"Classifying {len(names)} names ({total_remaining} total unclassified)...")

        client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)

        # Send in batches of 20
        BATCH = 20
        created = 0
        for i in range(0, len(names), BATCH):
            chunk = names[i : i + BATCH]
            self.stdout.write(f"  Batch {i // BATCH + 1}: {len(chunk)} names...")

            user_msg = "Classify these flower invoice names:\n" + json.dumps(chunk, indent=2)

            response = client.messages.create(
                model="claude-opus-4-8",
                max_tokens=4096,
                system=SYSTEM,
                messages=[{"role": "user", "content": user_msg}],
                tools=[
                    {
                        "name": "submit_classifications",
                        "description": "Submit structured classifications for all names",
                        "input_schema": _Response.model_json_schema(),
                    }
                ],
                tool_choice={"type": "tool", "name": "submit_classifications"},
            )

            tool_use = next(b for b in response.content if b.type == "tool_use")
            data = _Response.model_validate(tool_use.input)

            for raw_name, proposal in zip(chunk, data.classifications):
                if proposal is None:
                    self.stdout.write(f"    Skipping non-flower: {raw_name}")
                    continue

                obj, was_created = FlowerClassificationProposal.objects.update_or_create(
                    raw_name=raw_name,
                    defaults={
                        "proposed_category": proposal.category,
                        "proposed_variety": proposal.variety,
                        "proposed_color": proposal.color,
                        "proposed_type": proposal.type,
                        "proposed_design_category": proposal.design_category,
                        "scientific_name": proposal.scientific_name,
                        "reference_url": proposal.reference_url,
                        "notes": proposal.notes,
                        "status": FlowerClassificationProposal.STATUS_PENDING,
                    },
                )
                obj.products.set(name_to_products[raw_name])
                created += 1
                action = "Created" if was_created else "Updated"
                self.stdout.write(f"    {action}: {raw_name} → {proposal.variety} ({proposal.color})")

        self.stdout.write(self.style.SUCCESS(f"Done. {created} proposals ready for review at /flowers/proposals/"))
