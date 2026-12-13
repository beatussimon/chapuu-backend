# Store discounts and quantity pricing

## Setup

The store owner opens the web Menu Builder and expands **Online discount**.
Enter a percentage from 1 to 99 and a minimum subtotal in TSh, then save.
Use 0 for no minimum. Set the percentage to 0 to turn off the promotion.
It affects all qualifying online purchases at that store. Delivery charges are separate.

Edit a product to add up to 12 quantity prices. The regular price covers quantities
below the first break. Each break sets a lower unit price for **all** units of that
product, including variants with different options. Quantities increase from 2 up
to 999,999. The last break has no upper threshold. Existing stock limits still apply.

| Quantity | Unit price (TSh) |
|---|---:|
| 1–49 | 1,000 |
| 50–99 | 900 |
| 100 and above | 800 |

A basket of 50 costs 45,000 before extras. With a qualifying 10% online discount,
the buyer pays 40,500 before delivery. Because every unit takes the new rate, the
basket may cost less at a break than just below it. Choose breaks with this in mind.

## Calculation and release

1. Aggregate quantities by product within one store checkout.
2. Select the highest qualifying break, then add each line's option prices.
3. Compare that subtotal to the minimum. Round the percentage discount down to
   whole TSh. Walk-in POS still uses quantity prices, followed by its manual
   discount only.
4. Save the unit price, per-unit volume saving, applied percentage and actual order
   discount. Delivery updates retain those amounts. Existing orders keep their prices.

Deploy the additive catalog, stores and orders migrations with the backend.
Update both clients before enabling any offers. Offers default to off. Older
clients missing the expected discounted prices will need to update before
placing a discounted order.

Each checkout sends expected_unit_price on each item and expected_discount on
the order. The backend reads current products and store settings in the checkout
transaction, rejects changed offers and calculates the final payment itself.
On an ambiguous network failure, retry with the same idempotency key and payload.
If a price changes after a transfer, contact the store before paying again.

Run the Django orders.test_discounts, orders.test_checkout_replay and
catalog.test_live_menu tests in an isolated test environment. Run the web
productOptions and pricing/price Node tests from apps/web/src/utils.

Checkout refreshes prices for up to 200 distinct products per basket using the
existing store details request with a pricing query parameter of comma-separated
IDs. The response is private and uncached. A product with unavailable or changed
options must be reviewed before payment.

On Android, opening a configurable product shows the required and optional
choices, including any default extras. Customers can clear an optional default,
edit a line from the cart and review each selection and unit price at checkout.
Identical selections merge into one cart line. Different choices share the
product's quantity discount and available stock.
