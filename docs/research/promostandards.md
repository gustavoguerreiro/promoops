# Public Research — PromoStandards

Retrieved 2026-12-10. Public pages only.

## Verified

| Fact | Source |
|---|---|
| A volunteer-driven not-for-profit standards body for the promotional products industry. Members are suppliers, distributors and service providers | https://promostandards.org/ , https://github.com/PromoStandards |
| States it does not write or sell software; it publishes standards and developer guidance | https://promostandards.org/ |
| The standards documentation ("Docs and Specs") and the endpoint directory page are **login-restricted** | https://promostandards.org/standards-services/ , https://promostandards.org/standards-endpoints/ |
| A public read-only JSON service repository lists which companies expose which service type and version, e.g. `/companies/{code}/endpoints/types/INV?version=1.0.0` | https://promostandards.org/standards-services-api/ |
| Order Status 1.0.0 is SOAP 1.1 document/literal, namespace `http://www.promostandards.org/WSDL/OrderStatusService/1.0.0/`, operations `getOrderStatusDetails` / `getOrderStatusTypes` | WSDL in https://github.com/PromoStandards/OrderStatusDemoCSharp |
| Public sample code uses these operations: `getInventoryLevels` (wsVersion 1.2.1), `getProduct`, `getMediaContent`, `getConfigurationAndPricing` (1.0.0), `sendPO` | https://github.com/PromoStandards/productDemoPhp |
| A `sendPO` payload includes `orderType` (sample value `CONFIGURED`), `ShipmentArray/Shipment/ShipTo`, `LineItemArray/LineItem/{lineNumber, Quantity{uom,value}, unitPrice, extendedPrice, PartArray, Configuration}`, `currency`, `totalAmount` | `productDemoPhp/TestPoPromostandards.php` |
| Authentication uses `id` and `password` elements in the SOAP body, plus `wsVersion` | Generated stubs and PHP samples above |

## Not verified

Not verified because the official specs are behind a login:
- The full list of current services and versions (e.g. whether Inventory 2.0.0 or Order Status 2.0.0 are current).
- Inventory response element names.
- Order Shipment Notification structure.
- Purchase Order enumerations.
- The conformance and certification process.

These are **not** filled in from memory.

## Industry-standard practices

Widely documented in the industry generally, and labelled here as general knowledge rather than PromoStandards facts:
- Suppliers expose catalog, inventory, pricing, order status and shipment data to distributors.
- Distributors place configured orders: product, part/variant, decoration location and method, quantities, ship-to.
- Status updates move through received → production → shipped, with possible holds (e.g. art proof, credit).

## Project stance

PromoOps **borrows the shape** of these interfaces: SOAP/XML, numeric statuses, in-band errors, credentials in body, configured order lines. It uses them to make the legacy-integration problem realistic. It does **not** claim compatibility. Any future claim of PromoStandards conformance would need access to the official specs and the conformance process.
