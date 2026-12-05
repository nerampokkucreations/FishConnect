# FishConnect — Open Questions

Version 0.2 (DRAFT) · 2026-12-05

Each question has a **recommended default** that the other documents already assume.
Reply with the ID plus "OK", or with your change. ★ marks the questions that most affect how the system is built.

---

## W. Fish cleaning and final weight

| ID | Question | Why it matters | Recommended default |
|---|---|---|---|
| ★ OQ-W1 | Is the price applied to the weight **before** cleaning (gross, as in a typical Kerala fish market) or **after** cleaning (net)? Per stall, or per product? | It changes how prices are displayed, what weight the stall enters, and what the customer receives | **GROSS** by default. Each product can switch to NET (e.g. fillets, cleaned prawns). Always show the expected cleaned weight. |
| ★ OQ-W2 | What tolerance above the estimate may a stall bill without asking again? | It protects customers from surprise charges while avoiding constant approval requests | Stall default **10%**, platform cap **15%** |
| ★ OQ-W3 | If the final bill exceeds the approved maximum and the customer doesn't respond, what happens? | Fish is already cut, so the stall needs a clear rule | After **15 min**, the stall must **cap at the approved max** or reduce the quantity. It can never charge more without approval. |
| OQ-W4 | May staff record a customer's approval given **by phone call**? | Many customers won't watch the app | **Yes.** Requires `orders.finalize_bill`, is logged, and the customer is notified. |
| OQ-W5 | Rounding: round the final total to the nearest ₹1? | Cash handling | **Yes.** Half-up, with the rounding shown as a separate line. |
| OQ-W6 | Is the cleaning charge **per kg of gross weight**, per piece, or flat? Is it ever free? | Charge types to support | Support all of PER_KG / PER_PIECE / FLAT / NONE per product and preparation |
| OQ-W7 | Should customers be able to ask for a cleaning style not in the list, via a note? | Free text can create disputes | The note is allowed but **never changes the price**. The stall may reject the order. |
| OQ-W8 | For piece items (e.g. one Karimeen, one crab), bill per piece at a fixed price, or weigh each piece? | Fixed vs variable line | Stall chooses per product: PIECE fixed, or PIECE weighed (weight-variable) |
| OQ-W9 | Can a stall **substitute** a similar fish if the ordered one runs out? | It needs a customer-consent flow | **Not in the MVP.** The line is marked unavailable and its amount removed. |

## O. Ordering, timing and cancellation

| ID | Question | Why it matters | Recommended default |
|---|---|---|---|
| ★ OQ-O1 | ASAP orders only, or also **scheduled** pickup or delivery (e.g. "tomorrow 7–8 AM")? Pre-orders while the stall is closed? | Fish markets are morning-heavy, so this affects stock and the UI | **MVP: ASAP only, during open hours.** Time slots and pre-orders in Phase 6. |
| ★ OQ-O2 | Can a customer cancel after the stall starts preparing? Any cancellation fee? | Cut fish can't be resold | **No in-app cancellation from PREPARING onward.** No fees in the MVP. The stall can still cancel by agreement. |
| OQ-O3 | How long does the stall hold a ready pickup order before it may mark it no-show? | Perishable goods | **2 hours** (stall configurable) |
| OQ-O4 | How do we limit fake or abusive orders while phones aren't verified? | Cash on delivery without OTP is risky | New customers: max **2 active orders**, max **₹2,000** per order. Stalls can block customers. Repeated no-shows are flagged to the admin. |
| OQ-O5 | Acceptance timeout before an unanswered order expires? | Customer experience | **15 min** (stall configurable within platform limits) |
| OQ-O6 | Should the stall see the customer's phone number? | Delivery coordination vs privacy | **Yes, for the active order only.** Hidden after completion + 24 h. |

## D. Delivery and charges

| ID | Question | Why it matters | Recommended default |
|---|---|---|---|
| ★ OQ-D1 | Is **straight-line distance** acceptable for radius and fee bands, or is road distance needed? | Road distance needs a routing service, which can cost money | **Straight-line** for the MVP. Stalls set bands with that in mind. |
| OQ-D2 | If the final bill drops below the free-delivery threshold, is a delivery fee added back? | Fairness and simplicity | **No.** The fee is fixed at placement. |
| OQ-D3 | Should there be a platform-wide max delivery fee, or limits on stall-set fees? | Consumer protection | Max radius **10 km**, no fee cap. Revisit after the pilot. |
| OQ-D4 | How far should pickup-only stalls be shown from the customer? | Discovery | **15 km** |
| OQ-D5 | Can delivery be done by the stall's employees without app accounts? | Whether an employee login is needed for delivery staff | **Yes.** The order is updated by whoever has `orders.process`. |

## P/R. Payments, refunds and complaints

| ID | Question | Why it matters | Recommended default |
|---|---|---|---|
| ★ OQ-P1 | Is UPI paid only **at handover** (after the final bill), or can customers prepay before preparation? | Prepayment creates refunds and makes the final bill harder | **At handover only** in the MVP |
| OQ-P2 | Should we generate a UPI payment link or QR with the final amount pre-filled (a standard `upi://pay` deep link, free)? | Fewer payment errors | **Yes**, if the stall has a UPI ID. Payment is still confirmed manually by the stall. |
| ★ OQ-R1 | Complaint and refund window after completion, and who decides? | Perishable goods disputes | **6 hours**. The stall decides. The super admin can see disputes and suspend stalls with repeated issues, but doesn't adjudicate in the MVP. |
| OQ-R2 | Can customers attach photos to complaints? | Evidence vs storage cost | **Yes**, up to 3 photos, compressed |
| OQ-R3 | Does FishConnect publish platform-wide refund and cancellation terms? | Legal and consumer protection | **Yes.** Platform Terms + stall policy text. Have them legally reviewed before launch. |

## A/N. Accounts and onboarding

| ID | Question | Why it matters | Recommended default |
|---|---|---|---|
| ★ OQ-A1 | **Password reset for phone-only customers without SMS:** which option? (a) Optional email, used for reset. (b) Admin-assisted reset after verification by call. (c) Budget for SMS OTP before public launch (Indian SMS needs DLT registration). | Without OTP or email there's no self-service reset channel | **(a) + (b) for the pilot**, and **(c) planned before public launch**. Please confirm. |
| OQ-A2 | Is email mandatory for stall owners? | Reliable reset and notification channel | **Yes, mandatory for owners**, optional for customers |
| ★ OQ-N1 | What must a stall provide for approval: FSSAI registration number, ID proof, a photo of the stall? Should documents be uploaded and stored? | Food-safety compliance. Storing ID documents raises privacy obligations. | Require the **FSSAI number + stall photo**. The admin verifies by call or visit. **No ID-document uploads** in the MVP. |
| OQ-N2 | Who are the super admins at launch, and should there be a second admin for backup? | Access continuity | You, plus one backup admin, both with TOTP |

## L. Legal and compliance (confirm with a CA or lawyer before commercial launch)

| ID | Question | Recommended default |
|---|---|---|
| OQ-L1 | GST: fresh fish is generally GST-exempt, but cleaning services, frozen or processed items and delivery charges may be treated differently. Are stall receipts enough, or are GST invoices needed? | MVP issues **receipts** (not tax invoices). The tax fields are designed in and kept at 0 until confirmed. |
| OQ-L2 | Does FishConnect, as a marketplace, have e-commerce rule obligations (seller details display, grievance officer, etc.)? | Show the seller's name, address and FSSAI number on stall and order pages. Add a grievance contact page. Confirm with counsel. |
| OQ-L3 | DPDP Act 2023: privacy notice, consent, retention of order and payment records, deletion requests | Privacy notice + consent at signup. Anonymize on deletion. Keep financial records for the period counsel advises. |

## H. Hosting and operations

| ID | Question | Recommended default |
|---|---|---|
| OQ-H1 | OCI Always Free can reclaim idle instances. Will you upgrade the account to Pay-As-You-Go (still $0 if usage stays within Always Free) for stability? | **Yes**, with a billing alert at ₹1 |
| OQ-H2 | Staging environment on the same VM? | **Yes**, if memory allows. Otherwise local-only staging. |
| OQ-H3 | Domain name (e.g. fishconnect.in): do you own one? | Needed for TLS and email deliverability before the pilot |
| OQ-H4 | Where should the second off-site backup copy go? | Your own cloud drive or a second free object store. The encryption key is held offline by you. |

## B. Branding and product

| ID | Question | Recommended default |
|---|---|---|
| OQ-B1 | Do you have a logo, brand colors and a Malayalam brand name or tagline? | Otherwise I'll propose a neutral MUI theme (sea-blue primary) for you to approve |
| OQ-B2 | Who will translate and review the Malayalam UI text? | I draft it, and a native speaker reviews before the pilot |
| OQ-B3 | Which pilot stalls and which town or city? | Helps set default map center, radius and species seed list |
