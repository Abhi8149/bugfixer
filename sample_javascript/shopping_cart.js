/**
 * ShoppingCart (JavaScript demo for BugFixer Lite).
 *
 * Rules are written in the JSDoc of each method, with examples.
 * The examples describe the CORRECT behaviour.
 */

class ShoppingCart {
  constructor() {
    this.items = [];
  }

  /**
   * Add an item to the cart.
   * Rules:
   * - Name cannot be empty.
   * - Price cannot be negative.
   * - Quantity must be a positive integer (default 1).
   * - Adding the same name again increases its quantity.
   */
  addItem(name, price, quantity = 1) {
    if (!name) {
      throw new Error("Item name cannot be empty");
    }
    if (price < 0) {
      throw new Error("Price cannot be negative");
    }
    if (!Number.isInteger(quantity) || quantity <= 0) {
      throw new Error("Quantity must be positive");
    }

    const existing = this.items.find((item) => item.name === name);
    if (existing) {
      existing.quantity += quantity;
    } else {
      this.items.push({ name, price, quantity });
    }
  }

  /**
   * Remove ALL units of the named item from the cart.
   * Rules:
   * - Removing a name that is not in the cart must throw an Error.
   * - Other items must not be affected.
   * Example: cart has Book and Pen; removeItem("Pen") leaves only Book.
   * Removing "Missing" must throw and leave the cart unchanged.
   */
  removeItem(name) {
    const index = this.items.findIndex((item) => item.name === name);
    this.items.splice(index, 1);
  }

  /**
   * Total number of individual units in the cart (sum of quantities).
   * Example: 2 Books and 3 Pens give 5 (not 2).
   */
  getTotalQuantity() {
    return this.items.length;
  }

  /**
   * Final amount after a percentage discount, rounded to 2 decimals.
   * Rules:
   * - Discount must be between 0 and 100.
   * - Subtotal is price * quantity summed over items.
   * - 10 percent discount on a subtotal of 100 gives 90.
   * - 100 percent discount gives 0. Empty cart gives 0.
   */
  calculateTotal(discountPercent = 0) {
    if (discountPercent < 0 || discountPercent > 100) {
      throw new Error("Invalid discount percentage");
    }
    let subtotal = 0;
    for (const item of this.items) {
      subtotal += item.price * item.quantity;
    }
    const total = subtotal * (1 - discountPercent);
    return Math.round(total * 100) / 100;
  }
}

module.exports = { ShoppingCart };
