"""Explicit public projection. Never serialize the POS ProductVariant model."""
import re
from django.db.models import Exists, OuterRef, Prefetch, Q
from products.pack_sizes import BUNDLE_SIZES
from products.models import Product, ProductVariant, ProductPhoto
from inventory.models import Stock

def active_variants():
    return ProductVariant.objects.filter(is_active=True)

def visible_products(config):
    return Product.objects.filter(is_active=True).exclude(
        pk__in=config.hidden_products.values("pk")
    ).filter(Exists(active_variants().filter(product_id=OuterRef("pk"))))

def search_products(products, search):
    if not search:
        return products
    match = re.fullmatch(r"P[- ]?(\d{1,18})", search, flags=re.IGNORECASE | re.ASCII)
    if match:
        return products.filter(pk=int(match.group(1)))
    variant_matches = active_variants().filter(product_id=OuterRef("pk")).filter(
        Q(sku__icontains=search) | Q(attribute_values__value__icontains=search)
    )
    return products.filter(
        Q(name__icontains=search) | Q(brand__name__icontains=search) |
        Q(category__name__icontains=search) | Exists(variant_matches)
    )

def with_catalog_data(products):
    stock_exists = Stock.objects.filter(variant_id=OuterRef("pk"), location__is_active=True, quantity_on_hand__gt=0)
    bundle_stock = Stock.objects.filter(
        variant_id=OuterRef("pk"), location__is_active=True,
        quantity_on_hand__gte=OuterRef("online_wholesale_pack_size"),
    )
    variants = active_variants().annotate(in_stock=Exists(stock_exists), bundle_in_stock=Exists(bundle_stock)).prefetch_related(
        "attribute_values__attribute"
    ).order_by("sku", "pk")
    return products.select_related("brand", "category").annotate(
        has_photo=Exists(ProductPhoto.objects.filter(product_id=OuterRef("pk")))
    ).prefetch_related(Prefetch("variants", queryset=variants, to_attr="shop_variants"))

def project_product(product, wholesale):
    items = []
    for variant in product.shop_variants:
        price = variant.wholesale_price if wholesale else variant.retail_price
        items.append({
            "id": variant.pk,
            "sku": variant.sku,
            "attributes": [{"name": item.attribute.name, "value": item.value}
                           for item in sorted(variant.attribute_values.all(), key=lambda item: (item.attribute.name, item.value))],
            "unit_price": format(price, ".2f") if price > 0 else None,
            "in_stock": bool(variant.in_stock) if not wholesale else (
                variant.online_wholesale_pack_size in BUNDLE_SIZES and bool(variant.bundle_in_stock)),
            **({"pack_size": variant.online_wholesale_pack_size} if wholesale else {}),
        })
    return {
        "id": product.pk,
        "code": f"P-{product.pk}",
        "name": product.name,
        "brand": product.brand.name if product.brand else "",
        "category": product.category.name if product.category else "",
        "has_photo": bool(product.has_photo),
        "variants": items,
    }
