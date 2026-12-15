from decimal import Decimal

from django.db import models
from django.utils import timezone


class FlowerCategory(models.Model):
    name = models.CharField(max_length=100, unique=True)

    class Meta:
        verbose_name_plural = "flower categories"
        ordering = ["name"]

    def __str__(self):
        return self.name


class FlowerVariety(models.Model):
    category = models.ForeignKey(
        FlowerCategory, on_delete=models.CASCADE, related_name="varieties"
    )
    name = models.CharField(max_length=100)

    class Meta:
        verbose_name_plural = "flower varieties"
        ordering = ["category__name", "name"]
        unique_together = ("category", "name")

    def __str__(self):
        return f"{self.category.name} / {self.name}"


class Flower(models.Model):
    TYPE_STEM = "stem"
    TYPE_BRANCH = "branch"
    TYPE_PLANT = "plant"
    TYPE_BUNCH = "bunch"
    TYPE_CHOICES = [
        (TYPE_STEM, "Stem"),
        (TYPE_BRANCH, "Branch"),
        (TYPE_PLANT, "Plant"),
        (TYPE_BUNCH, "Bunch"),
    ]

    DESIGN_FOCAL = "focal"
    DESIGN_FILLER = "filler"
    DESIGN_LINE = "line"
    DESIGN_GREENERY = "greenery"
    DESIGN_CATEGORY_CHOICES = [
        (DESIGN_FOCAL, "Focal"),
        (DESIGN_FILLER, "Filler"),
        (DESIGN_LINE, "Line"),
        (DESIGN_GREENERY, "Greenery"),
    ]

    category = models.ForeignKey(
        FlowerCategory, on_delete=models.PROTECT, related_name="flowers"
    )
    variety = models.ForeignKey(
        FlowerVariety, on_delete=models.PROTECT, related_name="flowers"
    )
    color = models.CharField(max_length=50)
    type = models.CharField(max_length=10, choices=TYPE_CHOICES)
    design_category = models.CharField(
        max_length=10, choices=DESIGN_CATEGORY_CHOICES
    )
    image = models.ImageField(upload_to="flowers/%Y/%m/", blank=True, null=True)

    class Meta:
        verbose_name_plural = "flowers"
        ordering = ["category__name", "variety__name", "color"]
        unique_together = ("category", "variety", "color", "type", "design_category")

    def __str__(self):
        return f"{self.variety.name} - {self.color} ({self.get_type_display()})"

    @property
    def picker_label(self):
        """Category - variety - color, for choosing a flower off an invoice."""
        return f"{self.category.name} - {self.variety.name} - {self.color}"

    @property
    def current_avg_cost(self):
        result = InvoiceLineItem.objects.filter(
            product__flower=self, expired=False
        ).aggregate(avg=models.Avg("per_stem_cost"))
        avg = result["avg"]
        return avg.quantize(Decimal("0.01")) if avg is not None else Decimal("0.00")

    @property
    def quantity_on_hand(self):
        return sum((p.quantity_on_hand for p in self.products.all()), Decimal("0"))

    @property
    def swatch_background(self):
        from .thumbnails import colors_for

        colors = colors_for(self.color)
        if len(colors) == 1:
            return colors[0]
        return f"linear-gradient(90deg, {colors[0]} 50%, {colors[1]} 50%)"


class Vendor(models.Model):
    name = models.CharField(max_length=150, unique=True)
    abbreviation = models.CharField(
        max_length=12, blank=True, default="", help_text="Short code shown before product names, e.g. MAY"
    )
    contact_name = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True, default="")
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Customer(models.Model):
    name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30, blank=True)
    address = models.TextField(blank=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class Subscription(models.Model):
    customer = models.ForeignKey(
        Customer, on_delete=models.CASCADE, related_name="subscriptions"
    )
    sub_name = models.CharField(
        max_length=150, blank=True, default="", help_text="Business or personal name for this subscription"
    )
    current_price = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True
    )

    class Meta:
        ordering = ["customer__name", "sub_name"]

    def __str__(self):
        return f"{self.customer} — {self.sub_name}" if self.sub_name else str(self.customer)


class Product(models.Model):
    """A vendor's named product — the base inventory/arrangement unit. Only the
    plain product name is stored; the "<abbr> - <name>" label is computed and
    used just in the arrangement maker. The Flower taxonomy link is optional, so
    the app works without it."""

    KIND_FLOWER = "flower"
    KIND_HARD_GOOD = "hard_good"
    KIND_SUPPLY = "supply"
    KIND_CHOICES = [
        (KIND_FLOWER, "Flower"),
        (KIND_HARD_GOOD, "Hard good"),
        (KIND_SUPPLY, "Supplies"),
    ]
    # Kinds you can actually put in an arrangement. Supplies (tape, foam) are a
    # cost of doing business, not an ingredient of any one arrangement.
    ARRANGEABLE_KINDS = [KIND_FLOWER, KIND_HARD_GOOD]

    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="products")
    name = models.CharField(max_length=150)
    kind = models.CharField(
        max_length=20,
        choices=KIND_CHOICES,
        default=KIND_FLOWER,
        help_text=(
            "Hard goods (vases, ribbon) price at the lower hard-good markup. "
            "Supplies (tape, foam) are overhead — they never join an arrangement."
        ),
    )
    flower = models.ForeignKey(
        Flower,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="products",
    )

    class Meta:
        ordering = ["vendor__name", "name"]
        unique_together = ("vendor", "name")

    def __str__(self):
        return self.name

    @property
    def label(self):
        """Vendor-abbreviated label, e.g. "MAY - Freedom Rose Red 50cm".
        Computed on the fly (never stored) — shown in the inventory and
        arrangement-maker screens."""
        prefix = self.vendor.abbreviation or self.vendor.name
        return f"{prefix} - {self.name}"

    @property
    def quantity_in(self):
        """Stems received, from line items that haven't been expired."""
        result = self.line_items.filter(expired=False).aggregate(
            total=models.Sum("quantity")
        )
        return Decimal(result["total"] or 0)

    @property
    def quantity_used(self):
        """Stems consumed by arrangements."""
        result = self.arrangement_items.aggregate(total=models.Sum("quantity"))
        return Decimal(result["total"] or 0)

    @property
    def quantity_on_hand(self):
        """Inventory is derived, never stored: what came in less what was used."""
        return self.quantity_in - self.quantity_used

    @property
    def current_avg_cost(self):
        result = self.line_items.filter(expired=False).aggregate(
            avg=models.Avg("per_stem_cost")
        )
        avg = result["avg"]
        return avg.quantize(Decimal("0.01")) if avg is not None else Decimal("0.00")

    @property
    def value_in(self):
        """What this product cost, across line items still in stock."""
        result = self.line_items.filter(expired=False).aggregate(
            total=models.Sum("total_cost")
        )
        return result["total"] or Decimal("0.00")

    @property
    def value_used(self):
        """Dollar value of the stems arrangements consumed."""
        return (self.quantity_used * self.current_avg_cost).quantize(Decimal("0.01"))

    @property
    def usage_ratio(self):
        """Share of spend consumed — None when nothing was bought."""
        if not self.value_in:
            return None
        return self.value_used / self.value_in


class Invoice(models.Model):
    STATUS_PENDING = "pending_review"
    STATUS_CONFIRMED = "confirmed"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending Review"),
        (STATUS_CONFIRMED, "Confirmed"),
    ]

    vendor = models.ForeignKey(
        Vendor, on_delete=models.PROTECT, related_name="invoices", null=True, blank=True
    )
    vendor_invoice_number = models.CharField(max_length=100, blank=True, default="")
    date = models.DateField(default=timezone.now)
    file = models.FileField(upload_to="invoices/%Y/%m/", blank=True, null=True)
    raw_extracted_data = models.JSONField(blank=True, null=True)
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-date", "-created_at"]

    def __str__(self):
        vendor_name = self.vendor.name if self.vendor else "New Invoice"
        return f"{vendor_name} — {self.date}"

    @property
    def total_cost(self):
        total = Decimal("0.00")
        for item in self.line_items.all():
            total += item.total_cost
        return total

    @property
    def file_is_pdf(self):
        return bool(self.file) and self.file.name.lower().endswith(".pdf")

    @property
    def estimated_value_used(self):
        """Estimate of this delivery's value that arrangements consumed.

        Usage is tracked per product, not per delivery — an arrangement takes
        "a Freedom Rose", not "Tuesday's Freedom Rose" — so this apportions each
        product's used share evenly across the invoices that supplied it. It's
        an approximation, not a measured figure.
        """
        total = Decimal("0.00")
        for item in self.line_items.select_related("product").filter(expired=False):
            product = item.product
            if not product:
                continue
            came_in = product.quantity_in
            if not came_in:
                continue
            used_share = min(product.quantity_used / came_in, Decimal("1"))
            total += item.total_cost * used_share
        return total.quantize(Decimal("0.01"))

    @property
    def estimated_usage_pct(self):
        total = self.total_cost
        if not total:
            return None
        return self.estimated_value_used / total * 100


class InvoiceLineItem(models.Model):
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="line_items"
    )
    product = models.ForeignKey(
        Product,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="line_items",
    )
    kind = models.CharField(
        max_length=20, choices=Product.KIND_CHOICES, default=Product.KIND_FLOWER
    )
    name = models.CharField(max_length=150)
    quantity = models.PositiveIntegerField()
    total_cost = models.DecimalField(max_digits=8, decimal_places=2)
    per_stem_cost = models.DecimalField(max_digits=8, decimal_places=2, editable=False)
    flower = models.ForeignKey(
        Flower,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invoice_line_items",
    )
    size = models.CharField(max_length=50, blank=True)
    grade = models.CharField(max_length=50, blank=True)
    # Expiry lives here, not on the invoice: a delivery's flowers perish while
    # the vases that came with them do not.
    expired = models.BooleanField(default=False)
    expired_on = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return f"{self.name} x{self.quantity}"

    def save(self, *args, **kwargs):
        self.per_stem_cost = (
            (self.total_cost / self.quantity).quantize(Decimal("0.01"))
            if self.quantity
            else Decimal("0.00")
        )
        super().save(*args, **kwargs)


class FlowerClassificationProposal(models.Model):
    STATUS_PENDING = "pending"
    STATUS_APPROVED = "approved"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Pending"),
        (STATUS_APPROVED, "Approved"),
        (STATUS_REJECTED, "Rejected"),
    ]

    # The raw invoice name that was classified
    raw_name = models.CharField(max_length=150)
    # Products that share this raw name (may be from multiple vendors)
    products = models.ManyToManyField(Product, blank=True, related_name="classification_proposals")

    # Claude's proposal
    proposed_category = models.CharField(max_length=100)
    proposed_variety = models.CharField(max_length=100)
    proposed_color = models.CharField(max_length=50)
    proposed_type = models.CharField(max_length=10, choices=Flower.TYPE_CHOICES)
    proposed_design_category = models.CharField(max_length=10, choices=Flower.DESIGN_CATEGORY_CHOICES)
    scientific_name = models.CharField(max_length=150, blank=True)
    reference_url = models.URLField(blank=True)
    notes = models.TextField(blank=True)

    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_PENDING)
    # Set when approved — the Flower record that was created/linked
    flower = models.ForeignKey(Flower, on_delete=models.SET_NULL, null=True, blank=True, related_name="proposals")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["proposed_category", "proposed_variety", "proposed_color"]

    def __str__(self):
        return f"{self.raw_name} → {self.proposed_variety} ({self.status})"


class GlobalSettings(models.Model):
    markup_multiplier = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("4.00"))
    hard_good_markup_multiplier = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("2.00"),
        help_text="Markup for hard goods (vases, ribbon) — typically lower than flowers.",
    )

    class Meta:
        verbose_name_plural = "global settings"

    def __str__(self):
        return (
            f"Global settings (flowers x{self.markup_multiplier}, "
            f"hard goods x{self.hard_good_markup_multiplier})"
        )

    def save(self, *args, **kwargs):
        self.pk = 1
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        pass

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj
