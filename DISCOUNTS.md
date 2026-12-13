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

## Scheduled offers and POS

A product can have its own discount of 1–99% for both online and POS purchases.
A value of 0 turns it off. Product and store offers each have optional start
and end times. A blank start means the offer starts immediately. A blank end
keeps the offer running until disabled. An offer begins at its start time and
ends just before its end time. An order uses the checkout time, including
orders scheduled for future collection.

At POS, the store owner can replace the scheduled product percentage on one
line. A 0% override removes the promotion on that line. The schedule and all
other sales are unchanged. This also works when settling a table. The owner,
scheduled rate, actual rate and per-unit saving are recorded on the sale.

## Calculation and release

1. Aggregate quantities by product within one store checkout.
2. Select the highest qualifying break. Apply the effective product percentage
   to that unit price, rounding the saving down to two decimal places.
3. Add the full price of extras to each discounted unit, then multiply by quantity.
4. Compare the online subtotal to the store minimum. Round the store discount
   down to whole TSh. POS uses its manual bill discount in place of this offer.
5. Save the unit price, per-unit quantity and product savings, applied percentages
   and bill discount. Delivery updates retain the original savings.

For example, 50 units priced at TSh 900 each after quantity pricing qualify for
a 20% product discount. With TSh 50 in extras per unit, the price becomes
TSh 770 each. A qualifying 10% online offer reduces the TSh 38,500 subtotal
to TSh 34,650.

The product and store API fields are `discount_percent`, `discount_starts_at`
and `discount_ends_at`. Send ISO 8601 times with UTC or a numeric offset. To clear
a boundary send null in JSON or an empty multipart field. The menu returns
unmodified prices, tiers and schedules. The store detail response also includes
each requested product's schedule in `checkout_prices`. An online order must
omit `discount_percent` on items. At POS omit it for the scheduled rate, or
send an integer from 0 through 99 for an individual line override. In the order
response, item `discount_amount` is the per-unit product saving, separate from
the order-wide `discount_amount`.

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
