"""
Order Processing System (simplified version — same behaviour, less code).

Classes: Product -> Cart -> PricingEngine -> PriceBreakdown, with
Inventory and Order managing the stock/order lifecycle:
CREATED -> PLACED -> PAID -> SHIPPED, plus cancel and returns.

Money is rounded to 2 decimals. Tax by category: electronics 18%,
clothing 12%, grocery 5%, books 0%. Docstring examples are CORRECT.
"""

import math
from dataclasses import dataclass

TAX_RATES = {"electronics": 0.18, "clothing": 0.12, "grocery": 0.05, "books": 0.0}

# Shipping: base by discounted subtotal, plus weight surcharge.
FREE_ABOVE, MID_ABOVE = 500.0, 200.0
MID_SHIPPING, LOW_SHIPPING = 40.0, 60.0
FREE_KG, PER_EXTRA_KG = 5.0, 30.0


def _positive_int(value):
    if not isinstance(value, int) or value <= 0:
        raise ValueError("Quantity must be a positive integer")
    return value


@dataclass(eq=False)
class Product:
    """A sellable product. Price may change; paid orders are unaffected."""

    sku: str
    name: str
    category: str
    price: float
    weight_kg: float

    def __post_init__(self):
        if not self.sku:
            raise ValueError("SKU cannot be empty")
        if not self.name:
            raise ValueError("Product name cannot be empty")
        if self.category not in TAX_RATES:
            raise ValueError(f"Unknown category: {self.category}")
        if self.price < 0:
            raise ValueError("Price cannot be negative")
        if self.weight_kg <= 0:
            raise ValueError("Weight must be greater than zero")

    def set_price(self, new_price):
        if new_price < 0:
            raise ValueError("Price cannot be negative")
        self.price = new_price


class Inventory:
    """Stock per SKU. Available = physical stock - reserved stock."""

    def __init__(self):
        self._stock = {}
        self._reserved = {}

    def add_stock(self, product, quantity):
        _positive_int(quantity)
        self._stock[product.sku] = self.get_stock(product.sku) + quantity
        self._reserved.setdefault(product.sku, 0)

    def get_stock(self, sku):
        return self._stock.get(sku, 0)

    def get_reserved(self, sku):
        return self._reserved.get(sku, 0)

    def get_available(self, sku):
        return self.get_stock(sku) - self.get_reserved(sku)

    def reserve(self, sku, quantity):
        """Reserve units; error if more than available is requested."""
        _positive_int(quantity)
        if quantity > self.get_available(sku):
            raise ValueError(f"Not enough available stock for {sku}")
        self._reserved[sku] = self.get_reserved(sku) + quantity

    def release(self, sku, quantity):
        """Cancel a reservation: ONLY the reserved count decreases."""
        if quantity > self.get_reserved(sku):
            raise ValueError("Cannot release more than is reserved")
        self._reserved[sku] = self.get_reserved(sku) - quantity

    def commit(self, sku, quantity):
        """Ship units out: BOTH stock and reserved decrease.
        Example: stock 10, reserved 3, commit 3 -> stock 7, reserved 0."""
        if quantity > self.get_stock(sku):
            raise ValueError("Cannot commit more than the physical stock")
        if quantity > self.get_reserved(sku):
            raise ValueError("Cannot commit more than is reserved")
        self._stock[sku] = self.get_stock(sku) - quantity
        self._reserved[sku] = self.get_reserved(sku) - quantity

    def restock(self, sku, quantity):
        """Put returned units back into physical stock."""
        _positive_int(quantity)
        self._stock[sku] = self.get_stock(sku) + quantity
        self._reserved.setdefault(sku, 0)


class Cart:
    """Products + quantities, kept in insertion order."""

    def __init__(self):
        self._items = {}  # sku -> {"product": Product, "quantity": int}

    def add(self, product, quantity=1):
        """Add a product; adding the same SKU again increases quantity."""
        _positive_int(quantity)
        if product.sku in self._items:
            self._items[product.sku]["quantity"] += quantity
        else:
            self._items[product.sku] = {"product": product, "quantity": quantity}

    def remove(self, sku):
        if sku not in self._items:
            raise ValueError(f"SKU not in cart: {sku}")
        del self._items[sku]

    def is_empty(self):
        return not self._items

    def lines(self):
        return [
            {
                "sku": sku,
                "product": entry["product"],
                "quantity": entry["quantity"],
                "unit_price": entry["product"].price,
                "line_subtotal": round(entry["product"].price * entry["quantity"], 2),
                "weight_kg": entry["product"].weight_kg * entry["quantity"],
            }
            for sku, entry in self._items.items()
        ]

    def subtotal(self):
        return round(sum(line["line_subtotal"] for line in self.lines()), 2)

    def total_weight_kg(self):
        return sum(line["weight_kg"] for line in self.lines())



@dataclass(eq=False)
class Coupon:
    """Discount coupon: 'percent' or 'fixed', with optional rules.

    min_subtotal is checked on the cart subtotal before discount.
    eligible_categories=None means all categories count.
    max_discount, if set, caps the discount.
    """

    code: str
    discount_type: str
    value: float
    min_subtotal: float = 0
    eligible_categories: list = None
    max_discount: float = None
    active: bool = True

    def __post_init__(self):
        if not self.code:
            raise ValueError("Coupon code cannot be empty")
        if self.discount_type not in ("percent", "fixed"):
            raise ValueError("discount_type must be 'percent' or 'fixed'")
        if self.discount_type == "percent" and not 0 <= self.value <= 100:
            raise ValueError("Percent discount must be between 0 and 100")
        if self.discount_type == "fixed" and self.value < 0:
            raise ValueError("Fixed discount cannot be negative")
        if self.min_subtotal < 0:
            raise ValueError("min_subtotal cannot be negative")
        if self.max_discount is not None and self.max_discount < 0:
            raise ValueError("max_discount cannot be negative")
        for category in self.eligible_categories or []:
            if category not in TAX_RATES:
                raise ValueError(f"Unknown category: {category}")

    def is_eligible_line(self, line):
        return (self.eligible_categories is None
                or line["product"].category in self.eligible_categories)


@dataclass(eq=False)
class PriceBreakdown:
    """Itemised pricing result (see PricingEngine.calculate)."""

    subtotal: float
    discount: float
    tax: float
    shipping: float
    total: float
    line_details: list

    @property
    def discounted_subtotal(self):
        return round(self.subtotal - self.discount, 2)

    def as_dict(self):
        return {
            "subtotal": self.subtotal,
            "discount": self.discount,
            "discounted_subtotal": self.discounted_subtotal,
            "tax": self.tax,
            "shipping": self.shipping,
            "total": self.total,
            "line_details": self.line_details,
        }


class PricingEngine:
    """Pricing pipeline, in this fixed order:
    subtotal -> coupon discount -> tax (after discount) -> shipping -> total.
    """

    def calculate_discount(self, cart, coupon=None):
        """Coupon discount. Percent applies ONLY to eligible lines.
        Example: 10% electronics-only, books 100 + electronics 100 -> 10."""
        if coupon is None or not coupon.active:
            return 0.0
        if cart.subtotal() < coupon.min_subtotal:
            raise ValueError("Cart subtotal is below the coupon minimum")

        eligible = round(sum(
            line["line_subtotal"] for line in cart.lines()
            if coupon.is_eligible_line(line)), 2)

        if coupon.discount_type == "percent":
            discount = round(eligible * coupon.value / 100, 2)
        else:
            discount = round(min(coupon.value, eligible), 2)
        if coupon.max_discount is not None:
            discount = min(discount, coupon.max_discount)
        return round(min(discount, eligible), 2)

    def _allocate_discount(self, cart, coupon, discount):
        """Split discount over eligible lines pro-rata to their subtotals.
        Rounding difference is adjusted on the largest eligible line."""
        allocations = {line["sku"]: 0.0 for line in cart.lines()}
        eligible = [line for line in cart.lines()
                    if coupon is not None and coupon.is_eligible_line(line)]
        eligible_total = sum(line["line_subtotal"] for line in eligible)
        if not discount or not eligible_total:
            return allocations

        allocated = 0.0
        for line in eligible:
            share = round(discount * line["line_subtotal"] / eligible_total, 2)
            allocations[line["sku"]] = share
            allocated += share

        difference = round(discount - allocated, 2)
        if difference and eligible:
            largest = max(eligible, key=lambda line: line["line_subtotal"])
            allocations[largest["sku"]] += difference
            allocations[largest["sku"]] = round(allocations[largest["sku"]], 2)
        return allocations

    def calculate_tax_for_line(self, line, discount_allocated):
        """Tax AFTER discount. Example: 100 - 10 = 90, tax 90*0.18 = 16.2."""
        taxable = round(line["line_subtotal"] - discount_allocated, 2)
        return round(taxable * TAX_RATES[line["product"].category], 2)

    def calculate_shipping(self, cart, discounted_subtotal):
        """Base on DISCOUNTED subtotal: >=500 free, >=200 -> 40, else 60.
        First 5 kg free; each extra kg (or part, rounded UP) costs 30,
        even when base shipping is free. Example: 7.2 kg -> 90 surcharge."""
        if cart.is_empty():
            return 0.0
        if discounted_subtotal >= FREE_ABOVE:
            base = 0.0
        elif discounted_subtotal >= MID_ABOVE:
            base = MID_SHIPPING
        else:
            base = LOW_SHIPPING
        extra = cart.total_weight_kg() - FREE_KG
        surcharge = math.ceil(extra) * PER_EXTRA_KG if extra > 0 else 0.0
        return round(base + surcharge, 2)

    def calculate(self, cart, coupon=None):
        """Full pipeline. Empty cart -> all zeros."""
        subtotal = cart.subtotal()
        discount = self.calculate_discount(cart, coupon)
        allocations = self._allocate_discount(cart, coupon, discount)

        line_details, tax_total = [], 0.0
        for line in cart.lines():
            allocated = allocations.get(line["sku"], 0.0)
            tax = self.calculate_tax_for_line(line, allocated)
            tax_total += tax
            line_details.append({
                "sku": line["sku"],
                "quantity": line["quantity"],
                "unit_price": line["unit_price"],
                "line_subtotal": line["line_subtotal"],
                "discount_allocated": allocated,
                "taxable_amount": round(line["line_subtotal"] - allocated, 2),
                "tax": tax,
                "line_total": round(line["line_subtotal"] - allocated + tax, 2),
            })

        discounted = round(subtotal - discount, 2)
        shipping = self.calculate_shipping(cart, discounted)
        return PriceBreakdown(
            subtotal=subtotal, discount=discount, tax=round(tax_total, 2),
            shipping=shipping,
            total=round(discounted + tax_total + shipping, 2),
            line_details=line_details)



class Order:
    """Order lifecycle: CREATED -> PLACED -> PAID -> SHIPPED.
    Placing RESERVES stock; shipping COMMITS it; returns restock it."""

    def __init__(self, order_id, cart, inventory, coupon=None):
        if not order_id:
            raise ValueError("Order id cannot be empty")
        self.order_id = order_id
        self.cart = cart
        self.inventory = inventory
        self.coupon = coupon
        self.pricing_engine = PricingEngine()
        self.status = "CREATED"
        self.breakdown = None
        self.refund_due = 0.0
        self.total_refunded = 0.0
        self._paid_unit_price_incl_tax = {}
        self._returned = {}

    def place(self):
        """Price the cart and reserve every line, ALL-OR-NOTHING:
        if any line lacks stock, nothing stays reserved.
        Example: stock A=5, B=1; cart A=2, B=3 fails, A stays at 5."""
        if self.status != "CREATED":
            raise ValueError("Only a CREATED order can be placed")
        if self.cart.is_empty():
            raise ValueError("Cannot place an order with an empty cart")

        self.breakdown = self.pricing_engine.calculate(self.cart, self.coupon)
        reserved = []
        try:
            for line in self.cart.lines():
                self.inventory.reserve(line["sku"], line["quantity"])
                reserved.append(line)
        except ValueError:
            for line in reserved:
                self.inventory.release(line["sku"], line["quantity"])
            raise
        self.status = "PLACED"
        return self.breakdown

    def pay(self):
        """Freeze the per-unit paid price (after discount, incl. tax).
        Example: 2 x electronics @100 with 10% coupon -> 106.2 per unit."""
        if self.status != "PLACED":
            raise ValueError("Only a PLACED order can be paid")
        self._paid_unit_price_incl_tax = {
            detail["sku"]: detail["line_total"] / detail["quantity"]
            for detail in self.breakdown.line_details
        }
        self.status = "PAID"

    def ship(self):
        """Commit stock. Example: stock 10, reserved 3 -> after ship:
        stock 7, reserved 0, available 7."""
        if self.status != "PAID":
            raise ValueError("Only a PAID order can be shipped")
        for line in self.cart.lines():
            self.inventory.commit(line["sku"], line["quantity"])
        self.status = "SHIPPED"

    def cancel(self):
        """Cancel from CREATED/PLACED/PAID. Releases reservations only;
        physical stock never moved, so it stays exactly as before.
        Returns refund due (order total if paid, else 0)."""
        if self.status == "CREATED":
            self.status = "CANCELLED"
            return 0.0
        if self.status not in ("PLACED", "PAID"):
            raise ValueError(f"A {self.status} order cannot be cancelled")
        for line in self.cart.lines():
            self.inventory.release(line["sku"], line["quantity"])
        if self.status == "PAID":
            self.refund_due = self.breakdown.total
        self.status = "CANCELLED"
        return self.refund_due

    def return_items(self, sku, quantity):
        """Return units of a SHIPPED order; refund at the FROZEN paid
        price, never the current price. Example: paid 106.2/unit,
        price later 150 -> refund is still 106.2 per unit."""
        if self.status not in ("SHIPPED", "RETURNED"):
            raise ValueError("Only a SHIPPED order accepts returns")
        _positive_int(quantity)

        line = next((l for l in self.cart.lines() if l["sku"] == sku), None)
        if line is None:
            raise ValueError(f"SKU was not purchased in this order: {sku}")
        if self._returned.get(sku, 0) + quantity > line["quantity"]:
            raise ValueError("Cannot return more than was purchased")

        refund = round(self._paid_unit_price_incl_tax[sku] * quantity, 2)
        self.inventory.restock(sku, quantity)
        self._returned[sku] = self._returned.get(sku, 0) + quantity
        self.total_refunded = round(self.total_refunded + refund, 2)
        if all(self._returned.get(l["sku"], 0) >= l["quantity"]
               for l in self.cart.lines()):
            self.status = "RETURNED"
        return refund

    def get_returned_quantity(self, sku):
        return self._returned.get(sku, 0)


