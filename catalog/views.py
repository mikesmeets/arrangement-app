import datetime
import json
from decimal import Decimal, InvalidOperation

from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.forms import modelformset_factory
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .forms import (
    CustomerForm,
    FlowerForm,
    InvoiceFileForm,
    InvoiceForm,
    InvoiceLineItemForm,
    ManualStockForm,
    SubscriptionForm,
    VendorForm,
)
from .invoice_parsing import parse_invoice
from .models import (
    Customer,
    Flower,
    FlowerCategory,
    FlowerClassificationProposal,
    FlowerVariety,
    Invoice,
    InvoiceLineItem,
    Product,
    Subscription,
    Vendor,
)
from .thumbnails import render_thumbnail


def _inventory_delivery_rows():
    """The inventory report — nothing stored, all derived. One group per
    delivery (invoice), with its flowers and hard goods kept apart so a
    delivery's roses can expire without taking its vases with them.

    Used / on hand are per *product*: an arrangement consumes a product, not a
    particular delivery, so they can't be attributed to one invoice. Supplies
    are pure overhead and stay out of this view."""
    line_items = (
        InvoiceLineItem.objects.select_related("invoice__vendor", "product")
        .filter(
            product__kind__in=Product.ARRANGEABLE_KINDS,
            invoice__vendor__isnull=False,
        )
        .order_by("-invoice__date", "-invoice__id", "product__name")
    )
    rows = []
    by_invoice = {}
    product_stats = {}
    for item in line_items:
        row = by_invoice.get(item.invoice_id)
        if row is None:
            row = {
                "invoice": item.invoice,
                "flowers": {"items": [], "active": False},
                "hard_goods": {"items": [], "active": False},
                "value": Decimal("0.00"),
                "stems": Decimal("0"),
            }
            by_invoice[item.invoice_id] = row
            rows.append(row)

        product = item.product
        if product.id not in product_stats:
            product_stats[product.id] = {
                "used": product.quantity_used,
                "on_hand": product.quantity_on_hand,
            }
        stats = product_stats[product.id]
        bucket = (
            row["flowers"]
            if product.kind == Product.KIND_FLOWER
            else row["hard_goods"]
        )
        bucket["items"].append(
            {"item": item, "used": stats["used"], "on_hand": stats["on_hand"]}
        )
        if not item.expired:
            bucket["active"] = True
            row["value"] += item.total_cost
            row["stems"] += item.quantity
    return rows


@login_required
def inventory_list(request):
    return render(
        request,
        "catalog/inventory_list.html",
        {"delivery_rows": _inventory_delivery_rows()},
    )


@login_required
def inventory_expire(request):
    """Expire (or restore) one delivery's flowers, or its hard goods. The two
    move independently — flowers perish, the vases beside them don't."""
    if request.method == "POST":
        invoice_id = request.POST.get("invoice")
        kind = request.POST.get("kind")
        if invoice_id and kind in Product.ARRANGEABLE_KINDS:
            items = InvoiceLineItem.objects.filter(
                invoice_id=invoice_id, product__kind=kind
            )
            if request.POST.get("restore") == "1":
                items.update(expired=False, expired_on=None)
            else:
                items.update(expired=True, expired_on=timezone.localdate())
    return render(
        request,
        "catalog/_inventory_vendors.html",
        {"delivery_rows": _inventory_delivery_rows()},
    )


def _product_for(vendor, name, flower=None, kind=None):
    """Get-or-create the vendor's Product for this name, keeping its optional
    flower mapping and its flower/hard-good kind current."""
    product, _ = Product.objects.get_or_create(
        vendor=vendor,
        name=name,
        defaults={"flower": flower, "kind": kind or Product.KIND_FLOWER},
    )
    changed = []
    if flower is not None and product.flower_id != flower.id:
        product.flower = flower
        changed.append("flower")
    if kind and product.kind != kind:
        product.kind = kind
        changed.append("kind")
    if changed:
        product.save(update_fields=changed)
    return product


@login_required
def inventory_add(request):
    """Hand-entered stock is saved as a one-line invoice — invoices are the only
    source of stock, so there's nowhere else for it to live."""
    if request.method == "POST":
        form = ManualStockForm(request.POST)
        if form.is_valid():
            data = form.cleaned_data
            kind = data["kind"]
            product = _product_for(data["vendor"], data["name"], data["flower"], kind)
            invoice = Invoice.objects.create(
                vendor=data["vendor"],
                date=data["date_received"],
                status=Invoice.STATUS_CONFIRMED,
            )
            quantity = data["quantity"]
            InvoiceLineItem.objects.create(
                invoice=invoice,
                product=product,
                kind=kind,
                name=data["name"],
                quantity=quantity,
                total_cost=data["per_stem_cost"] * quantity,
                flower=data["flower"],
                size=data["size"],
                grade=data["grade"],
            )
            messages.success(request, "Stock added as a one-line invoice.")
            return redirect("inventory-list")
    else:
        form = ManualStockForm()
    return render(request, "catalog/inventory_form.html", {"form": form})


@login_required
def vendor_add(request):
    is_modal = bool(request.htmx)
    if request.method == "POST":
        form = VendorForm(request.POST)
        if form.is_valid():
            vendor = form.save()
            if is_modal:
                response = HttpResponse("")
                response["HX-Trigger"] = json.dumps(
                    {"vendor-added": {"id": vendor.id, "label": str(vendor)}}
                )
                return response
            messages.success(request, "Vendor added.")
            return redirect("vendor-list")
    else:
        form = VendorForm(initial={"name": request.GET.get("name", "").strip()})
    template = "catalog/_vendor_form_modal.html" if is_modal else "catalog/vendor_form.html"
    return render(request, template, {"form": form, "title": "Add Vendor"})


@login_required
def vendor_list(request):
    vendors = Vendor.objects.all()
    return render(request, "catalog/vendor_list.html", {"vendors": vendors})


@login_required
def vendor_edit(request, pk):
    vendor = get_object_or_404(Vendor, pk=pk)
    if request.method == "POST":
        form = VendorForm(request.POST, instance=vendor)
        if form.is_valid():
            form.save()
            messages.success(request, "Vendor updated.")
            return redirect("vendor-list")
    else:
        form = VendorForm(instance=vendor)
    return render(
        request,
        "catalog/vendor_form.html",
        {"form": form, "title": "Edit Vendor", "vendor": vendor},
    )


@login_required
def vendor_options(request):
    vendors = Vendor.objects.all()
    return render(request, "catalog/_vendor_options.html", {"vendors": vendors})


@login_required
def customer_add(request):
    is_modal = bool(request.htmx)
    if request.method == "POST":
        form = CustomerForm(request.POST)
        if form.is_valid():
            customer = form.save()
            if is_modal:
                response = HttpResponse("")
                response["HX-Trigger"] = json.dumps(
                    {"customer-added": {"id": customer.id, "label": str(customer)}}
                )
                return response
            messages.success(request, "Customer added.")
            return redirect("customer-list")
    else:
        form = CustomerForm(initial={"name": request.GET.get("name", "").strip()})
    template = "catalog/_customer_form_modal.html" if is_modal else "catalog/customer_form.html"
    return render(request, template, {"form": form, "title": "Add Customer"})


@login_required
def customer_list(request):
    customers = Customer.objects.all()
    return render(request, "catalog/customer_list.html", {"customers": customers})


@login_required
def customer_edit(request, pk):
    customer = get_object_or_404(Customer, pk=pk)
    if request.method == "POST":
        form = CustomerForm(request.POST, instance=customer)
        if form.is_valid():
            form.save()
            messages.success(request, "Customer updated.")
            return redirect("customer-list")
    else:
        form = CustomerForm(instance=customer)
    return render(
        request,
        "catalog/customer_form.html",
        {"form": form, "title": "Edit Customer", "customer": customer},
    )


@login_required
def customer_options(request):
    customers = Customer.objects.all()
    return render(request, "catalog/_customer_options.html", {"customers": customers})


@login_required
def subscription_list(request):
    subscriptions = Subscription.objects.select_related("customer")
    return render(
        request, "catalog/subscription_list.html", {"subscriptions": subscriptions}
    )


@login_required
def subscription_add(request):
    if request.method == "POST":
        form = SubscriptionForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, "Subscription added.")
            return redirect("subscription-list")
    else:
        form = SubscriptionForm()
    return render(
        request,
        "catalog/subscription_form.html",
        {"form": form, "title": "Add Subscription"},
    )


@login_required
def subscription_edit(request, pk):
    subscription = get_object_or_404(Subscription, pk=pk)
    if request.method == "POST":
        form = SubscriptionForm(request.POST, instance=subscription)
        if form.is_valid():
            form.save()
            messages.success(request, "Subscription updated.")
            return redirect("subscription-list")
    else:
        form = SubscriptionForm(instance=subscription)
    return render(
        request,
        "catalog/subscription_form.html",
        {"form": form, "title": "Edit Subscription", "subscription": subscription},
    )


SORT_FIELDS = {
    "category": lambda row: row["variety"].category.name.lower(),
    "variety": lambda row: row["variety"].name.lower(),
    "design_category": lambda row: row["design_categories"].lower(),
    "on_hand": lambda row: row["total_on_hand"],
    "avg_cost": lambda row: row["avg_cost"],
}


def _sort_url(request, field, current_sort):
    params = request.GET.copy()
    params["sort"] = f"-{field}" if current_sort == field else field
    return f"?{params.urlencode()}"


@login_required
def flower_list(request):
    flowers = Flower.objects.select_related("category", "variety")

    category_id = request.GET.get("category", "").strip()
    if category_id:
        flowers = flowers.filter(category_id=category_id)

    variety_query = request.GET.get("variety", "").strip()
    if variety_query:
        flowers = flowers.filter(variety__name__icontains=variety_query)

    design_category = request.GET.get("design_category", "").strip()
    if design_category:
        flowers = flowers.filter(design_category=design_category)

    color_query = request.GET.get("color", "").strip()
    if color_query:
        flowers = flowers.filter(color__icontains=color_query)

    variety_rows = []
    seen_variety_ids = {}
    for flower in flowers:
        row = seen_variety_ids.get(flower.variety_id)
        if row is None:
            row = {"variety": flower.variety, "flowers": []}
            seen_variety_ids[flower.variety_id] = row
            variety_rows.append(row)
        row["flowers"].append(flower)

    for row in variety_rows:
        flist = row["flowers"]
        row["total_on_hand"] = sum(f.quantity_on_hand for f in flist)
        costs = [f.current_avg_cost for f in flist if f.current_avg_cost]
        row["avg_cost"] = sum(costs) / len(costs) if costs else Decimal("0.00")
        row["design_categories"] = ", ".join(
            sorted({f.get_design_category_display() for f in flist})
        )

    on_hand_min = request.GET.get("on_hand_min", "").strip()
    if on_hand_min:
        try:
            threshold = Decimal(on_hand_min)
        except InvalidOperation:
            pass
        else:
            variety_rows = [r for r in variety_rows if r["total_on_hand"] >= threshold]

    avg_cost_min = request.GET.get("avg_cost_min", "").strip()
    if avg_cost_min:
        try:
            threshold = Decimal(avg_cost_min)
        except InvalidOperation:
            pass
        else:
            variety_rows = [r for r in variety_rows if r["avg_cost"] >= threshold]

    sort = request.GET.get("sort", "").strip()
    sort_field = sort.lstrip("-")
    if sort_field in SORT_FIELDS:
        variety_rows.sort(key=SORT_FIELDS[sort_field], reverse=sort.startswith("-"))

    sort_urls = {field: _sort_url(request, field, sort) for field in SORT_FIELDS}
    sort_indicators = {
        field: ("▼" if sort == f"-{field}" else "▲" if sort == field else "")
        for field in SORT_FIELDS
    }

    return render(
        request,
        "catalog/flower_list.html",
        {
            "variety_rows": variety_rows,
            "categories": FlowerCategory.objects.all(),
            "design_category_choices": Flower.DESIGN_CATEGORY_CHOICES,
            "selected_category": category_id,
            "variety_query": variety_query,
            "selected_design_category": design_category,
            "color_query": color_query,
            "on_hand_min": on_hand_min,
            "avg_cost_min": avg_cost_min,
            "current_sort": sort,
            "sort_urls": sort_urls,
            "sort_indicators": sort_indicators,
            "any_filter_active": bool(
                category_id
                or variety_query
                or design_category
                or color_query
                or on_hand_min
                or avg_cost_min
            ),
        },
    )


@login_required
def flower_detail(request, pk):
    flower = get_object_or_404(
        Flower.objects.select_related("category", "variety"), pk=pk
    )
    history = list(
        InvoiceLineItem.objects.filter(product__flower=flower)
        .select_related("invoice__vendor")
        .order_by("invoice__date")
    )
    rows = []
    prev_cost = None
    for item in history:
        direction = None
        delta_abs = None
        if prev_cost is not None:
            diff = item.per_stem_cost - prev_cost
            delta_abs = abs(diff)
            if diff > 0:
                direction = "up"
            elif diff < 0:
                direction = "down"
            else:
                direction = "flat"
        rows.append({"item": item, "direction": direction, "delta_abs": delta_abs})
        prev_cost = item.per_stem_cost
    rows.reverse()

    return render(
        request, "catalog/flower_detail.html", {"flower": flower, "rows": rows}
    )


@login_required
def flower_add(request):
    is_modal = bool(request.htmx)
    if request.method == "POST":
        form = FlowerForm(request.POST, request.FILES)
        if form.is_valid():
            flower = form.save()
            if not flower.image:
                content = render_thumbnail(flower)
                flower.image.save(content.name, content, save=True)
            if is_modal:
                response = HttpResponse("")
                response["HX-Trigger"] = json.dumps(
                    {"flower-added": {"id": flower.id, "label": str(flower)}}
                )
                return response
            messages.success(request, "Flower added.")
            return redirect("flower-detail", pk=flower.pk)
    else:
        form = FlowerForm()
    template = "catalog/_flower_form_modal.html" if is_modal else "catalog/flower_form.html"
    return render(request, template, {"form": form, "title": "Add Flower"})


@login_required
def flower_options(request):
    flowers = Flower.objects.select_related("category", "variety")
    return render(request, "catalog/_flower_options.html", {"flowers": flowers})


@login_required
def flower_edit(request, pk):
    flower = get_object_or_404(Flower, pk=pk)
    if request.method == "POST":
        form = FlowerForm(request.POST, request.FILES, instance=flower)
        if form.is_valid():
            form.save()
            messages.success(request, "Flower updated.")
            return redirect("flower-detail", pk=flower.pk)
    else:
        form = FlowerForm(instance=flower)
    return render(
        request,
        "catalog/flower_form.html",
        {"form": form, "title": "Edit Flower", "flower": flower},
    )


@login_required
def invoice_list(request):
    invoices = Invoice.objects.select_related("vendor").prefetch_related("line_items")
    return render(request, "catalog/invoice_list.html", {"invoices": invoices})


@login_required
def invoice_delete(request, pk):
    invoice = get_object_or_404(Invoice, pk=pk)
    if request.method == "POST":
        invoice.delete()
        messages.success(request, "Invoice deleted.")
        return redirect("invoice-list")
    return redirect("invoice-review", pk=pk)


def _suggest_flower(name):
    """Best-effort match of an invoice line item's name against the flower taxonomy."""
    name_lower = name.lower()
    candidates = list(Flower.objects.select_related("variety", "category"))
    for flower in candidates:
        if flower.variety.name.lower() in name_lower and flower.color.lower() in name_lower:
            return flower
    for flower in candidates:
        if flower.variety.name.lower() in name_lower:
            return flower
    return None


def _suggest_vendor(name):
    """Best-effort match of an extracted vendor name against existing vendors."""
    name = (name or "").strip()
    if not name:
        return None
    match = Vendor.objects.filter(name__iexact=name).first()
    if match:
        return match
    match = Vendor.objects.filter(name__icontains=name).first()
    if match:
        return match
    # The printed name may carry extra words (e.g. "Mayesh Wholesale" for a
    # vendor saved as "Mayesh"), so also look for an on-file name inside it.
    lowered = name.lower()
    for vendor in Vendor.objects.all():
        if vendor.name.lower() in lowered:
            return vendor
    return None


@login_required
def invoice_create(request):
    if request.method == "POST":
        invoice = Invoice.objects.create()
        return redirect("invoice-review", pk=invoice.pk)
    return redirect("invoice-list")


def _run_extraction(invoice):
    result = parse_invoice(invoice.file)
    invoice.raw_extracted_data = {
        "vendor_name": result.vendor_name,
        "invoice_number": result.invoice_number,
        "date": result.date,
        "line_items": [
            {
                "name": li.name,
                "size": li.size,
                "grade": li.grade,
                "total_cost": str(li.total_cost) if li.total_cost is not None else None,
                "quantity": li.quantity,
            }
            for li in result.line_items
        ],
        "error": result.error,
    }
    # Auto-fill the vendor invoice number (a plain string, no matching needed)
    # without clobbering anything already entered by hand.
    if result.invoice_number and not invoice.vendor_invoice_number:
        invoice.vendor_invoice_number = result.invoice_number
    # Pull the invoice date if Claude returned a parseable one.
    if result.date:
        try:
            invoice.date = datetime.date.fromisoformat(result.date)
        except ValueError:
            pass
    # Match the extracted vendor name to one on file (if any) and select it.
    # When nothing matches, the review page offers a one-click "create vendor".
    if not invoice.vendor_id:
        matched = _suggest_vendor(result.vendor_name)
        if matched:
            invoice.vendor = matched
    invoice.save()
    return result


InvoiceLineItemFormSet = modelformset_factory(
    InvoiceLineItem,
    form=InvoiceLineItemForm,
    fields=["name", "kind", "quantity", "total_cost", "flower", "size", "grade"],
    extra=1,
    can_delete=True,
)


@login_required
def invoice_review(request, pk):
    invoice = get_object_or_404(Invoice.objects.select_related("vendor"), pk=pk)
    queryset = invoice.line_items.select_related("flower")

    if request.method == "POST" and "save_details" in request.POST:
        details_form = InvoiceForm(request.POST, instance=invoice)
        if details_form.is_valid():
            invoice = details_form.save()
            messages.success(request, "Details saved.")
            return redirect("invoice-review", pk=invoice.pk)
        file_form = InvoiceFileForm(instance=invoice)
        formset = InvoiceLineItemFormSet(queryset=queryset)

    elif request.method == "POST" and "extract_file" in request.POST:
        details_form = InvoiceForm(instance=invoice)
        file_form = InvoiceFileForm(request.POST, request.FILES, instance=invoice)
        formset = InvoiceLineItemFormSet(queryset=queryset)
        if file_form.is_valid() and file_form.cleaned_data.get("file"):
            invoice = file_form.save()
            result = _run_extraction(invoice)
            if result.error:
                messages.warning(
                    request,
                    f"Automatic extraction didn't run: {result.error} Add line items manually below.",
                )
            else:
                for li in result.line_items:
                    InvoiceLineItem.objects.create(
                        invoice=invoice,
                        name=li.name,
                        size=li.size,
                        grade=li.grade,
                        total_cost=li.total_cost or Decimal("0.00"),
                        quantity=li.quantity,
                        flower=_suggest_flower(li.name),
                    )
                messages.success(
                    request,
                    f"Extracted {len(result.line_items)} line item(s) below.",
                )
            return redirect("invoice-review", pk=invoice.pk)
        if not file_form.errors:
            file_form.add_error("file", "Choose a file to extract.")

    elif request.method == "POST" and "confirm" in request.POST:
        details_form = InvoiceForm(instance=invoice)
        file_form = InvoiceFileForm(instance=invoice)
        formset = InvoiceLineItemFormSet(request.POST, queryset=queryset)
        was_new = invoice.status != Invoice.STATUS_CONFIRMED
        if not invoice.vendor_id:
            messages.error(request, "Pick a vendor before confirming.")
        elif formset.is_valid():
            new_and_changed = formset.save(commit=False)
            for obj in formset.deleted_objects:
                obj.delete()
            for line_item in new_and_changed:
                line_item.invoice = invoice
                line_item.save()
            # Stock is derived from these line items — nothing is copied into a
            # separate table, so re-confirming an edited invoice can't duplicate.
            added = 0
            for line_item in invoice.line_items.select_related("flower"):
                line_item.product = _product_for(
                    invoice.vendor, line_item.name, line_item.flower, line_item.kind
                )
                line_item.save(update_fields=["product"])
                added += 1
            invoice.status = Invoice.STATUS_CONFIRMED
            invoice.save()
            verb = "created" if was_new else "updated"
            messages.success(
                request, f"Invoice {verb}. {added} line item(s) in stock."
            )
            return redirect("inventory-list")

    else:
        details_form = InvoiceForm(instance=invoice)
        file_form = InvoiceFileForm(instance=invoice)
        formset = InvoiceLineItemFormSet(queryset=queryset)

    return render(
        request,
        "catalog/invoice_review.html",
        {
            "invoice": invoice,
            "form": details_form,
            "file_form": file_form,
            "formset": formset,
            "kind_subtotals": _invoice_kind_subtotals(invoice),
        },
    )


def _invoice_kind_subtotals(invoice):
    """Per-kind dollar subtotals (flowers / hard goods / supplies) for the saved
    line items, in that order, skipping kinds with nothing on the invoice."""
    labels = dict(Product.KIND_CHOICES)
    buckets = {}
    for line_item in invoice.line_items.all():
        bucket = buckets.setdefault(
            line_item.kind,
            {"label": labels.get(line_item.kind, line_item.kind),
             "total": Decimal("0.00"), "qty": 0},
        )
        bucket["total"] += line_item.total_cost
        bucket["qty"] += line_item.quantity
    order = [Product.KIND_FLOWER, Product.KIND_HARD_GOOD, Product.KIND_SUPPLY]
    return [buckets[kind] for kind in order if kind in buckets]


@login_required
def flower_classify_run(request):
    """Trigger the classify_flowers management command in a background thread."""
    if request.method != "POST":
        return HttpResponse(status=405)
    import threading
    from django.core.management import call_command
    overwrite = request.POST.get("overwrite") == "1"

    def _run():
        try:
            call_command("classify_flowers", overwrite=overwrite, limit=20)
        except Exception:
            pass

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    messages.success(request, "Classifying next 20 flowers — refresh in ~15 seconds to see proposals.")
    return redirect("flower-proposals")


@login_required
def flower_proposals(request):
    pending = FlowerClassificationProposal.objects.filter(
        status=FlowerClassificationProposal.STATUS_PENDING
    ).prefetch_related("products")
    approved_count = FlowerClassificationProposal.objects.filter(
        status=FlowerClassificationProposal.STATUS_APPROVED
    ).count()
    rejected_count = FlowerClassificationProposal.objects.filter(
        status=FlowerClassificationProposal.STATUS_REJECTED
    ).count()
    unclassified_count = (
        Product.objects.filter(kind=Product.KIND_FLOWER, flower__isnull=True)
        .values("name").distinct().count()
    )
    return render(request, "catalog/flower_proposals.html", {
        "proposals": pending,
        "approved_count": approved_count,
        "rejected_count": rejected_count,
        "unclassified_count": unclassified_count,
    })


def _fetch_wikipedia_image(flower, reference_url):
    """Download the Wikipedia article lead image and save to flower.image. Best-effort."""
    if "wikipedia.org/wiki/" not in reference_url:
        return False
    try:
        import json
        import urllib.request
        from urllib.parse import unquote, urlparse
        from django.core.files.base import ContentFile

        page_title = unquote(urlparse(reference_url).path.split("/wiki/")[-1])
        api_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{page_title}"
        req = urllib.request.Request(api_url, headers={"User-Agent": "TreBlooms/1.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
        img_url = (data.get("originalimage") or data.get("thumbnail") or {}).get("source")
        if not img_url:
            return False
        img_req = urllib.request.Request(img_url, headers={"User-Agent": "TreBlooms/1.0"})
        with urllib.request.urlopen(img_req, timeout=15) as img_resp:
            ext = img_url.split(".")[-1].split("?")[0].lower()
            filename = f"{page_title}.{ext}"
            flower.image.save(filename, ContentFile(img_resp.read()), save=True)
        return True
    except Exception:
        return False


@login_required
def flower_fetch_image(request, pk):
    """POST: fetch Wikipedia image for an existing flower via its proposal reference_url."""
    if request.method != "POST":
        return HttpResponse(status=405)
    flower = get_object_or_404(Flower, pk=pk)
    wiki_url = request.POST.get("wiki_url", "").strip()
    # Try supplied URL first, then fall back to any approved proposal's reference_url
    if not wiki_url:
        proposal = flower.proposals.exclude(reference_url="").first()
        wiki_url = proposal.reference_url if proposal else ""
    if wiki_url:
        ok = _fetch_wikipedia_image(flower, wiki_url)
        if ok:
            messages.success(request, "Wikipedia image fetched.")
        else:
            messages.error(request, "Could not fetch image from Wikipedia.")
    else:
        messages.warning(request, "No Wikipedia URL found for this flower.")
    return redirect("flower-edit", pk=pk)


@login_required
def flower_proposal_action(request, pk):
    if request.method != "POST":
        return HttpResponse(status=405)
    proposal = get_object_or_404(FlowerClassificationProposal, pk=pk)
    action = request.POST.get("action")

    if action == "approve":
        category, _ = FlowerCategory.objects.get_or_create(name=proposal.proposed_category)
        variety, _ = FlowerVariety.objects.get_or_create(
            category=category, name=proposal.proposed_variety
        )
        flower, _ = Flower.objects.get_or_create(
            category=category,
            variety=variety,
            color=proposal.proposed_color,
            type=proposal.proposed_type,
            design_category=proposal.proposed_design_category,
        )
        # Fetch Wikipedia lead image if not already set
        if not flower.image and proposal.reference_url:
            _fetch_wikipedia_image(flower, proposal.reference_url)

        proposal.flower = flower
        proposal.status = FlowerClassificationProposal.STATUS_APPROVED
        proposal.save()
        # Link all associated products to this flower
        proposal.products.update(flower=flower)

    elif action == "reject":
        proposal.status = FlowerClassificationProposal.STATUS_REJECTED
        proposal.save()

    # Return the next pending proposal card or empty string (HTMX will remove it)
    return HttpResponse(status=204)
