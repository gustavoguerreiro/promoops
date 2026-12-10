# Public Research — HIT Promotional Products

Retrieved 2026-12-10 with automated fetches of public pages only. No authenticated service was called. No endpoint listed below was invoked.

> PromoOps is an independent portfolio project. Nothing here describes HIT's internal systems; it only records what HIT publishes.

## Retrieval log

| URL | Result |
|---|---|
| https://www.hitpromo.net/ | HTTP 403 to the automated fetcher. Content **not verified** |
| https://ds.hitpromo.net/site/resources | HTTP 403. Content **not verified** |
| https://ppds.hitpromo.net/site/resources | HTTP 200. Title "Hit Promotional Products Standard Data Services - Resources Site" |
| https://promostandards.org/member-spotlight-hit-promotional-products/ | HTTP 200. Member spotlight article, undated (it references 2024 board seats) |
| https://github.com/PromoStandards/OrderStatusDemoCSharp | HTTP 200. Contains a WSDL/XSD set generated against HIT's public Order Status endpoint |
| https://github.com/PromoStandards/productDemoPhp | HTTP 200. PHP sample consuming HIT PromoStandards endpoints |

## Verified public information

### Company profile
Source: the PromoStandards member spotlight. It is undated, so the figures may be out of date.
- Family-owned supplier, in the promotional products industry for over 50 years. Headquartered in Largo, Florida.
- Self-described as ranking among the top five U.S. suppliers.
- Production facilities in Florida, New Jersey, Ohio and Wisconsin.
- About 1.4 million sq. ft. of production space, about 3,000 team members, "more than 3,500 orders daily", about $200M of inventory on hand.
- PromoStandards Advisory Supplier member with board representation (2024).
- The CIO is quoted as saying order status, tracking and invoice data are served "nearly in real-time and at scale" through PromoStandards.

### Public integration surface
Source: https://ppds.hitpromo.net/site/resources.
- The page lists public SOAP endpoints for **Inventory** (PromoStandards 1.0.0 and 1.2.1 documentation linked), **OrderStatus 1.0.0**, and **OrderShipmentNotification 1.0.0**.
- It also lists a proprietary "Hit PO Service" with methods `getPo`, `getPoChanges` and `updatePoLine`. These take a `credential` parameter described as a DS credential. This service is **HIT-specific, not a PromoStandards service**.
- Public sample code also references Product Data (`getProduct`), Media Content (`getMediaContent`), Pricing and Configuration (`getConfigurationAndPricing`, wsVersion 1.0.0) and a PromoStandards `sendPO` test endpoint (source: `productDemoPhp/TestProductData.php` and `TestPoPromostandards.php`).

### Contract details verified from published WSDL/XSD
These describe HIT's public PromoStandards Order Status 1.0.0 endpoint. Source: `OrderStatusDemoCSharp/.../OrderStatus_v1_0_0.wsdl` and `GetOrderStatusDetailsResponse.xsd`.
- Namespace: `http://www.promostandards.org/WSDL/OrderStatusService/1.0.0/`.
- SOAP 1.1, document/literal. `soapAction` equals the operation name.
- Operations: `getOrderStatusDetails` and `getOrderStatusTypes`.
- Response shape: `OrderStatusArray/OrderStatus/{purchaseOrderNumber, OrderStatusDetailArray/OrderStatusDetail/{factoryOrderNumber, statusID, statusName, expectedShipDate, expectedDeliveryDate, ResponseToArray, additionalExplanation, responseRequired, validTimestamp}}`, plus an optional top-level `errorMessage`.
- `statusID` is an integer enumeration. The XSD contains the values 10, 11, 20, 30, 40, 41, 42, 43, 44, 60, 70, 75, 80 and 99, with 20 listed twice, which is apparently a defect in the published schema. **The XSD does not name the codes**; `statusName` is free text.
- Authentication: `id` / `password` / `wsVersion` fields in the request body (seen in the generated Java stub field list). Errors are reported in-band via `errorMessage`, not as SOAP faults.

## Not verified

- HIT product categories, decoration methods, production lead times, rush services, freight policies and artwork requirements. The main site returned 403, so these are **not** sourced from HIT.
- Any internal architecture, ERP vendor or business rules. None of these were published, and none are assumed.

## How this project uses the information

- The simulated legacy ERP (Phase 2) exposes a SOAP 1.1 document/literal interface **inspired by** the public Order Status 1.0.0 shape: in-band `errorMessage`, numeric status codes with a separate free-text name, and credentials in the body.
- The simulation is **not** a PromoStandards implementation, is not conformance-tested, and must never be described as either.
- Numeric status codes in the simulation get **project-defined** names, documented as fiction in [`business-domain.md`](business-domain.md). This is because the public XSD does not define names.
- No HIT endpoint is called at runtime. All integrations target local simulators.
