import django, os
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
django.setup()
from catalog.models import Product
prods = list(Product.objects.filter(name__icontains="anemone"))
print(f"Found {len(prods)} product(s)")
for p in prods:
    print(f"  {p.label}  id={p.id}  avg_cost=${p.current_avg_cost}")
    for li in p.line_items.filter(expired=False):
        print(f"    inv={li.invoice_id}  qty={li.quantity}  total=${li.total_cost}  per_stem=${li.per_stem_cost}")
