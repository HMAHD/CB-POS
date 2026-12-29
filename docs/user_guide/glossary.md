# CB POS User Guide — Locked Sri Lankan Retail Glossary & Style Contract

This document is the **single source of truth** for the Sinhala (`si`) and Sri Lankan Tamil (`ta`) editions of the CB POS v1.5.0 User Guide (`docs/user_guide/{si,ta}/chapters_*.html`).

**Core rule — Transcreate by concept, never translate English sentences literally.** For every paragraph, callout, quote, caption, and table row, ask: *"What does a Sri Lankan grocery, hardware, or pharmacy shop owner actually need to understand or do here?"* Write short, direct, active-voice sentences natively. Drop every English idiom and metaphor.

---

## 1. Sinhala Voice Contract (`docs/user_guide/si/`)

- **Register:** Natural, polite, everyday Sri Lankan Sinhala — warm, respectful, and easy to read on the first pass.
- **Address:** Always `ඔබ` / `ඔබේ` (never `ඔයා` / `ඔයාගේ`).
- **Imperatives:** Clear polite forms: `කරන්න`, `බලන්න`, `තෝරන්න`, `සුරකින්න`, `විවෘත කරන්න`, `ඇතුළත් කරන්න`.
- **Consistent spelling & negation:**
  - ALWAYS `නැහැ` (never `නෑ`).
  - ALWAYS `විදිහට` (never `විදියට`).
  - ALWAYS `පාරිභෝගිකයා` / `පාරිභෝගිකයන්` (never `කස්ටමර්`).
  - ALWAYS `VAT` (never mix `වැට්`).
- **Mandatory disambiguations:**
  - `කාණ්ඩය` = **Product Category ONLY**. For pharmacy/grocery stock batch lots, ALWAYS write `බැච් (Batch)` — NEVER `කාණ්ඩ` for batches!
  - Hardware shop type = `හාඩ්වෙයාර් කඩය`; Settings sidebar = **`හාඩ්වෙයාර්`** (matches `si.json`). Never use `දෘඩාංග` for the Settings page.
  - Hold bill = explain as `තාවකාලිකව රඳවාගත් බිල` (referencing button **`තැන්පත්`** so cashiers do not confuse it with a cash/bank deposit).
  - Blind count = `පද්ධතියේ ගාණ නොබලා මුලින් ලාච්චුව ගණන් කිරීම` (NEVER `අන්ධ ගණන් කිරීම` / `අන්ධව`).
- **Chapter numbering:**
  - Header eyebrow: `පරිච්ඡේදය 01` .. `පරිච්ඡේදය 17`
  - Prose cross-references: `1 වන පරිච්ඡේදය` .. `17 වන පරිච්ඡේදය`
- **Connect footer lead label:** `මේ පරිච්ඡේදය සම්බන්ධ වන තැන්:`

---

## 2. Sri Lankan Tamil Voice Contract (`docs/user_guide/ta/`)

- **Register:** Clear, warm, polite **Sri Lankan Tamil** business standard (natural across Jaffna, Batticaloa, Colombo, and Upcountry shops). Neither Tamil Nadu/Chennai colloquial slang nor archaic Pandita textbook Tamil.
- **Address:** Always `நீங்கள்` / `உங்கள்` (never `நீங்க` / `உங்க`).
- **Imperatives & verbs:** `செய்யுங்கள்`, `பாருங்கள்`, `வைத்துக்கொள்ளுங்கள்`, `தேர்ந்தெடுக்கவும்`, `சரிபார்க்கவும்`, `சேமிக்கவும்`, `முன்பு`, `பிறகு`, `இல்லாவிட்டால்`, `இரண்டு`, `மூன்று`, `நான்கு`, `ஐந்து`, `நேற்றைய`, `மாதம்`, `மாலை`.
- **ZERO-TOLERANCE BANNED Chennai colloquialisms:**
  - `பண்ணுங்க`, `பண்ணி`, `பண்ணும்`, `பண்ணவா`, `பண்ற`, `வச்சுக்கோங்க`, `வச்சுக்குங்க`, `வச்சிடுங்க`, `வச்சிக்க`, `வச்சிருக்கிற`, `வச்சு`
  - `போயிடும்`, `ஆகிடும்`, `ஆச்சு`, `போச்சு`, `ஒண்ணோட ஒண்ணு`, `முன்னாடி`, `பின்னாடி`, `இல்லேன்னா`, `தெரிஞ்சுக்கோங்க`, `தெரிஞ்சு`
  - `ஆன் பண்`, `ஆஃப் பண்`, `ரெண்டு`, `நாலு`, `அஞ்சு`, `நேத்தைய`, `சாயந்திரம்`, `கடைல`, `பாக்குறீங்க`, `பாஸ் ஆச்சு`
  - Disrespectful singular imperatives: `பாரு`, `மறந்திடு`, `போடு`
  - Pronouns: `நீங்க`, `உங்க`
- **BANNED archaic / confusing textbook words:** `சுழியம்` (write `எதுவும் இல்லை` or `0`).
- **Blind count:** `எதிர்பார்க்கப்படும் தொகையைப் பார்க்காமல் பணத்தை எண்ணுதல்` (NEVER `கண்மூடி எண்ணிக்கை`).
- **Chapter numbering:**
  - Header eyebrow: `அத்தியாயம் 01` .. `அத்தியாயம் 17`
  - Prose cross-references: `அத்தியாயம் 1` .. `அத்தியாயம் 17`
- **Connect footer lead label:** `இந்த அத்தியாயத்துடன் தொடர்புடைய பகுதிகள்:`
- **Zero untranslated English leakage:** Translate role table headers (`நிர்வாகி` / `மேலாளர்` / `காசாளர்` / `களஞ்சியப் பொறுப்பாளர்` / `கணக்காளர்`), colophon subtitle (no `Editorial Retail Playbook`), and section titles.

---

## 3. Locked 39-Term Sri Lankan Retail Glossary

Bold UI labels in prose must match `cbpos/i18n/{si,ta}.json` verbatim. Surrounding prose uses the natural guide term.

| EN Term | `si.json` (UI) | SI Prose Standard | `ta.json` (UI) | SL TA Prose Standard |
| :--- | :--- | :--- | :--- | :--- |
| Dashboard | උපකරණ පුවරුව | මුල් තිරය / උපකරණ පුවරුව | முகப்பு பலகை | முகப்புத் திரை / முகப்பு பலகை |
| Inventory | තොග කළමනාකරණය | තොග සහ භාණ්ඩ ලැයිස්තුව | சரக்கு மேலாண்மை | சரக்குப் பட்டியல் / சரக்கு மேலாண்மை |
| Purchasing | මිලදී ගැනීම් | බඩු මිලදී ගැනීම් | கொள்முதல் | கொள்முதல் |
| Customers | පාරිභෝගිකයන් | පාරිභෝගිකයන් (no `කස්ටමර්`) | வாடிக்கையாளர்கள் | வாடிக்கையாளர்கள் |
| Reports | වාර්තා | වාර්තා | அறிக்கைகள் | அறிக்கைகள் |
| Documents | ලේඛන | ලේඛන (බිල් සහ කෝටේෂන්) | ஆவணங்கள் | ஆவணங்கள் |
| Users | පරිශීලකයින් | සේවක ගිණුම් / පරිශීලකයින් | பயனர்கள் | பணியாளர் கணக்குகள் / பயனர்கள் |
| Price Lists | මිල ලැයිස්තු | මිල ලැයිස්තු | விலைப் பட்டியல்கள் | விலைப் பட்டியல்கள் |
| Promotions | ප්‍රවර්ධන | වට්ටම් දීමනා / ප්‍රවර්ධන | சலுகைகள் | தள்ளுபடிச் சலுகைகள் |
| Stock Control | තොග පාලනය | තොග පාලනය | சரக்கு கட்டுப்பாடு | இருப்புக் கட்டுப்பாடு |
| Stock Count | තොග ගණන් කිරීම | තොග ගණන් කිරීම | சரக்கு எண்ணிக்கை | சரக்கு எண்ணிக்கை |
| Stock Adjustments | තොග සකස් කිරීම් | තොග සකස් කිරීම් | இருப்பு சரிசெய்தல் | இருப்புத் திருத்தம் |
| Reorder Point | නැවත ඇණවුම් මට්ටම | නැවත ඇණවුම් මට්ටම | மறு ஆர்டர் | மறு ஆர்டர் நிலை |
| Warranty & Repairs | වගකීම් සහ අලුත්වැඩියා | වගකීම් සහ අලුත්වැඩියා | உத்தரவாதம் & பழுதுபார்ப்பு | உத்தரவாதம் மற்றும் பழுதுபார்ப்பு |
| Settings | සැකසුම් | සැකසුම් | அமைப்புகள் | அமைப்புகள் |
| Settings → Hardware | හාඩ්වෙයාර් | **`හාඩ්වෙයාර්`** | ஹார்ட்வேர் | **`ஹார்ட்வேர்`** (prose: வன்பொருள்) |
| Settings → Receipt → Display | පෙනුම | **`පෙනුම`** | காட்சி | **`காட்சி`** |
| Data Safety | දත්ත ආරක්ෂාව | දත්ත ආරක්ෂාව | தரவு பாதுகாப்பு | தரவுப் பாதுகாப்பு |
| Shift | මුරය | මුරය (Shift) | ஷிப்ட் | பணிமுறை (ஷிப்ட்) |
| Cash Drawer | ලාච්චුව | මුදල් ලාච්චුව | பணப்பெட்டி | பணப்பெட்டி (no `லாச்சி`/`டிராயர்`) |
| Hold / Recall | තැන්පත් / නැවත ගන්න | තාවකාලිකව රඳවාගත් බිල (**`තැන්පත්`**) / **`නැවත ගන්න`** | நிறுத்து / மீட்டெடு | பில்லை நிறுத்தி வைத்தல் / மீட்டெடுத்தல் |
| Void / Refund | අවලංගු / ආපසු ගෙවීම | අවලංගු කිරීම / මුදල් ආපසු දීම | ரத்து / திரும்பப் பெறு | ரத்து செய்தல் / பணம் திருப்பிச் செலுத்தல் |
| Payment | ගෙවීම | ගෙවීම | கட்டணம் | கொடுப்பனவு / கட்டணம் |
| Walk-in Customer | සාමාන්‍ය පාරිභෝගික | සාමාන්‍ය පාරිභෝගිකයා | சாதாரண வாடிக்கையாளர் | சாதாரண வாடிக்கையாளர் |
| Supplier | සැපයුම්කරු | සැපයුම්කරු | வழங்குநர் | வழங்குநர் (never mix 3 terms) |
| Purchase Order (PO) | මිලදී ගැනීමේ ඇණවුම් | ඇණවුම (PO) | கொள்முதல் ஆர்டர்கள் | கொள்முதல் ஆர்டர் (PO) |
| Goods Received (GRN) | ලැබුණු භාණ්ඩ | ලැබුණු භාණ්ඩ පත්‍රිකාව (GRN) | பெற்ற பொருட்கள் | சரக்குப் பெறுகைப் பத்திரம் (GRN) |
| Commit Stock | තොගයට එකතු කරන්න | **`තොගයට එකතු කරන්න`** | இருப்பில் சேர்க்கவும் | **`இருப்பில் சேர்க்கவும்`** |
| Payables | ගෙවිය යුතු මුදල් | සැපයුම්කරුට ගෙවිය යුතු මුදල් | செலுத்த வேண்டியவை | செலுத்த வேண்டிய நிலுவை |
| Credit Limit / Debt | ණය සීමාව / හිඟ ණය | ණය සීමාව / හිඟ ණය | கடன் வரம்பு / நிலுவைக் கடன் | கடன் எல்லை / நிலுவைக் கடன் |
| Admin / Manager / Cashier | පරිපාලක / කළමනාකරු / කැෂියර් | පරිපාලක / කළමනාකරු / කැෂියර් | நிர்வாகி / மேலாளர் / காசாளர் | நிர்வாகி / மேலாளர் / காசாளர் |
| Setup Wizard | CB POS ආරම්භක සැකසුම | පළමු වර සැකසුම් පියවර (**`CB POS ආරම්භක සැකසුම`**) | CB POS அமைப்பு வழிகாட்டி | முதல் முறை அமைப்பு வழிகாட்டி |
| Warranty Remedy | විසඳුම | වගකීම යටතේ ලබා දෙන විසඳුම (අලුත්වැඩියාව හෝ මාරු කිරීම) | பரிகாரம் | உத்தரவாதத் தீர்வு (பழுதுபார்ப்பு அல்லது மாற்றீடு) |
| Cash Movement Audit | මුදල් ලාච්චු ගනුදෙනු විගණනය | ලාච්චුවට මුදල් දැමීම් සහ ගැනීම් වාර්තාව | பண நகர்வு தணிக்கை | பணப்பெட்டி பணப் பரிமாற்றத் தணிக்கை |
| Shift Variance Report | මුර වෙනස්කම් වාර්තාව | **`මුර වෙනස්කම් වාර්තාව`** | ஷிப்ட் வித்தியாச அறிக்கை | **`ஷிப்ட் வித்தியாச அறிக்கை`** |
| Shared Secret | පොදු මුරපදය (verify UI) | පරිගණක සම්බන්ධ කරන පොදු මුරපදය | பகிரப்பட்ட கடவுச்சொல் | கணினிகளை இணைக்கும் பகிரப்பட்ட கடவுச்சொல் |
| Serial / IMEI | සීරියල් අංකය | සීරියල් / IMEI අංකය | வரிசை எண் | வரிசை எண் (Serial / IMEI) |
| Cart | — | බිල් ලැයිස්තුව | வண்டி | விற்பனைப் பட்டியல் |
| Sidebar | — | වම් පැති මෙනුව | பக்கப் பட்டை | இடது பக்கப் பட்டை |
| Print Labels / Import CSV | **`ලේබල් ප්‍රින්ට් කරන්න`** / **`CSV එකක් ඉම්පෝර්ට් කරන්න`** | match UI verbatim | (check `ta.json` UI) | explain plainly; quote UI accurately |
| Statement | ගිණුම් සටහන | ගිණුම් සටහන (Statement) | அறிக்கை | கணக்கு அறிக்கை (Statement) |
| Proforma / Quotation | මිල ගණන් පත්‍රිකාව / කෝටේෂන් | මිල ගණන් පත්‍රිකාව (Quotation / Proforma) | மேற்கோள்கள் | விலைமதிப்பீடு (Quotation / Proforma) |
| X-Read / Z-Report | X-වාර්තාව / Z-වාර්තාව | X-වාර්තාව / Z-වාර්තාව | X-அறிக்கை / Z-அறிக்கை | X-அறிக்கை / Z-அறிக்கை |

*(Note: for `ta.json` buttons `btn_print_labels` and `btn_import_csv` where UI still has colloquial wording, describe the action clearly in natural Sri Lankan Tamil prose rather than repeating Chennai slang uncritically.)*

---

## 4. Mandatory First-Use Acronym Explanations & Banned Dev Jargon

Always introduce these in plain shopkeeper terms the **first time** they appear in a chapter file:

- **GRN** — Goods Received Note: SI `සැපයුම්කරුගෙන් බඩු ලැබුණු බව සටහන් කර තොගයට එකතු කරන පත්‍රිකාව (GRN)` | TA `வழங்குநரிடம் இருந்து சரக்குப் பெற்றதைப் பதிவு செய்து இருப்பில் சேர்க்கும் பத்திரம் (GRN)`
- **PO** — Purchase Order: SI `සැපයුම්කරුට යවන ඇණවුම් පත්‍රිකාව (PO)` | TA `வழங்குநருக்கு அனுப்பும் கொள்முதல் ஆர்டர் (PO)`
- **AVCO** — Average Cost: SI `අලුත් සහ පැරණි තොග මිල අනුව ගණනය කරන සාමාන්‍ය පිරිවැය (AVCO)` | TA `பழைய மற்றும் புதிய கொள்முதல் விலையின் சராசரி அடக்க விலை (AVCO)`
- **FEFO** — First-Expired, First-Out: SI `කලින් කල් ඉකුත් වෙන බැච් එක මුලින්ම විකිණීම (FEFO)` | TA `முதலில் காலாவதியாகும் தொகுதியை முதலில் விற்பனை செய்யும் முறை (FEFO)`
- **RMA** — Return Merchandise Authorization: SI `වගකීම් යටතේ සැපයුම්කරුට අලුත්වැඩියාවට හෝ මාරු කිරීමට යැවීමේ ලේඛනය (RMA)` | TA `உத்தரவாதத்தின் கீழ் வழங்குநருக்குப் பழுதுபார்ப்பு அல்லது மாற்றீட்டிற்காக அனுப்பும் பதிவு (RMA)`
- **KPI** — SI `කඩේ ප්‍රධාන විකුණුම් සහ ලාභ ඉලක්කම් (KPI)` | TA `கடையின் முக்கிய விற்பனை மற்றும் லாபக் குறியீடுகள் (KPI)`
- **SSCL** — Social Security Contribution Levy: SI `සමාජ ආරක්ෂණ දායකත්ව බද්ද (SSCL)` | TA `சமூகப் பாதுகாப்புப் பங்களிப்பு வரி (SSCL)`
- **VAT / Input VAT / Output VAT** — SI `විකුණුම් මත අය කරන VAT (Output VAT) සහ බඩු මිලදී ගැනීමේදී ගෙවන VAT (Input VAT)` | TA `விற்பனை மீது வசூலிக்கும் VAT (Output VAT) மற்றும் கொள்முதலில் செலுத்தும் VAT (Input VAT)`
- **Proforma** — SI `විකිණීමට කලින් දෙන මිල ගණන් පත්‍රිකාව (Proforma / කෝටේෂන්)` | TA `விற்பனைக்கு முன்பு வழங்கும் விலைமதிப்பீட்டுப் பத்திரம் (Proforma / மேற்கோள்)`
- **X-Read / Z-Report** — SI `මුරය අතරතුර ගන්නා තාවකාලික සාරාංශය (X-වාර්තාව)` / `මුරය අවසානයේ මුදල් ගණන් කර ලබා ගන්නා අවසන් වාර්තාව (Z-වාර්තාව)` | TA `பணிமுறையின் நடுவே பார்க்கும் இடைக்காலச் சுருக்கம் (X-அறிக்கை)` / `பணிமுறையின் முடிவில் பணம் எண்ணிய பின் பெறும் இறுதி அறிக்கை (Z-அறிக்கை)`

**Banned raw developer tokens (NEVER include in prose, replace with plain shopkeeper meaning):**
`AFTER_BASE`, `INTAKE`, `IN_INSPECTION`, `SUPPLIER_DISPATCHED`, `StockMovement`, `AuditLog`, `VACUUM`, `PRAGMA integrity_check`, `PRAGMA`, `HarfBuzz`, `Zero-Telemetry`, `USB HID`, `CR/LF`, `Spooler`, `Corporate Navy PDF`, `master-detail`, `paginated`, `VID:PID`, `SMTP` (explain as email server details in plain language if needed).

---

## 5. Forbidden Idiom Calques (Drop Completely)

### Sinhala (`si`) — Banned → Replace With
- `නිස්කලංක offline වාර්තාවක්` / `නිස්කලංක` / `සන්සුන්` → `සරල, පැහැදිලි` / `අන්තර්ජාලය නැතුවම වැඩ කරන පද්ධතියක්`
- `වෙන්වුණු පුරුදු හතරකින්` → `තැන් හතරකින් වැඩ කරන කරදරය`
- `වඩාත් සැහැල්ලු, පිළිවෙළ කඩයක්` → `වේගවත්ව සහ නිවැරදිව කඩය කරගෙන යන්න`
- `සැකසුම් විශාරද` → `පළමු වර සැකසුම් පියවර` (**`CB POS ආරම්භක සැකසුම`**)
- `දුවන එකතුව` → `දැනට බිලේ මුළු එකතුව`
- `අවංක ලාච්චුවක්` → `මුදල් හිඟ නොවන නිවැරදි ලාච්චුවක්`
- `අන්ධ ගණන් කිරීම` / `අන්ධව` → `පද්ධතියේ ගාණ නොබලා මුලින් ලාච්චුව ගණන් කිරීම`
- `හොඳ හිතට වෙනස් කිරීම්` → `බෝනස් ලකුණු එකතු කිරීම හෝ වැරදි නිවැරදි කිරීම`
- `මිල බලය` → `මිල පාලනය සහ වට්ටම්`
- `එකම වහලක් යටට ගේනවා` → `එකම තැනකින් කරගන්න පුළුවන්`
- `ආකර්ශනීය මිලකරණය (.99)` → brief optional rounding note (not a headline)
- `වීදුරුවක් වගේ පැහැදිලිව` → `කිසිම අඩුවක් නැතුව පැහැදිලිව`
- `ස්ථිර ස්නැප්ෂොට් පොරොන්දුව` → `විකුණන වෙලාවේ තිබුණු වගකීම් කොන්දේසි වෙනස් නොවී සුරැකීම`
- `හොඳ මෙවලම් නිශ්ශබ්දව හැඩගැහෙනවා` → `කඩේ වැඩ කරන විදිහටම පද්ධතිය හදාගන්න පුළුවන්`
- `ෂෙයාර් කරපු රහසක්` → `පරිගණක සම්බන්ධ කරන පොදු මුරපදය`
- `කර්තෘ සටහන` → `ප්‍රකාශන විස්තර`
- `ප්‍රතිකාරය` / `ප්‍රතිකාර` → `විසඳුම`
- `මුදල් ප්‍රවාහන` → `මුදල් ලාච්චු ගනුදෙනු`
- `කමිට්` → `තොගයට එකතු කරන්න`
- `විෂය පථය` / `අතිච්ඡාදන` / `නිෂ්කාශනය` → plain everyday Sinhala (`අදාළ වන භාණ්ඩ`, `වට්ටම් දෙකක් ගැටෙන බව`, `වට්ටම් දාලා විකුණා අවසන් කිරීම`)

### Tamil (`ta`) — Banned → Replace With
- `கண்மூடி எண்ணிக்கை` → `எதிர்பார்க்கப்படும் தொகையைப் பார்க்காமல் பணத்தை எண்ணுதல்`
- `நாலு தனித்தனி பழக்கத்துல ஓடுது` → `நான்கு தனித்தனி முறைகளில் இயங்குகின்றன`
- `ஜன்னல் உறைஞ்சு நிக்காது` / `சன்னல்ல` → `திரை முடங்கி நிற்காது` / `ஒரே திரையில்`
- `கசிவு` (near oil/bottles) → `சரக்கு இழப்பு` / `கணக்குக் குறைவு`
- `தள்ளிவிடவோ` → `தள்ளுபடியில் முன்கூட்டியே விற்பனை செய்யவோ`
- `பளபளக்கணும்` → `தெளிவாகவும் துல்லியமாகவும் இருக்க வேண்டும்`
- `அணு-பாதுகாப்பான` → `இடைவெளியற்ற பாதுகாப்பான`
- `கத்தி மாதிரி தெளிவா` → `மிகத் தெளிவாகவும் கூர்மையாகவும்`
- `மார்ஜினை சத்தமில்லாம கரைக்குது` → `லாப வரம்பை அறியாமலேயே குறைக்கிறது`
- `தெர்மல் பிரிண்டர் சத்தமில்லாம இருக்கு` → `தெர்மல் அச்சுப்பொறி அச்சிடவில்லை`
- `நேர்மையான பணப்பெட்டி` → `கணக்குத் தவறாத பணப்பெட்டி`
- `அமைதியான இடது பக்கப் பட்டை` / `நிம்மதியான மாஸ்டர்-டீடெய்ல்` → `தெளிவான இடது பக்கப் பட்டை` / `எளிமையான திரை அமைப்பு`
- `செலவுக்கு குறைவான பாதுகாப்பு வலை` → `அடக்க விலையை விடக் குறைவாக விற்காமல் தடுக்கும் பாதுகாப்பு`
- `அப்டேட் இருக்கானு பாரு` → `புதுப்பிப்புகளைச் சரிபார்க்கவும்`
- `நம்பின மெயின் பிசியை மறந்திடு` → `முதன்மைக் கணினியை நீக்கவும்`
- `Editorial Retail Playbook` → translate naturally in Tamil (e.g., `சில்லறை வணிக வழிகாட்டிப் பதிப்பு`)

---

## 6. Unified HTML Markup Contract (Matches `docs/user_guide/styles.css`)

Keep ALL filenames, `#ch-1..#ch-17` IDs, internal `#...` anchors, `{{SCREENSHOTS}}`, `{{LOGO_DARK}}`, `{{LOGO_LIGHT}}`, and exact PNG filenames unchanged. Standardize markup across all 3 split files:

- **Chapter title:** `<h1 class="ch-title">…</h1>` preceded by `<div class="ch-eyebrow">පරිච්ඡේදය XX</div>` (SI) or `<div class="ch-eyebrow">அத்தியாயம் XX</div>` (TA).
- **Section heads:** `<h2 class="section-head">…</h2>` and `<h3 class="sub-head">…</h3>`.
- **Screen keys:** Always wrap label+desc inside an inner `<div>`:
  ```html
  <div class="screen-key">
    <div class="key-item"><span class="key-num">1</span><div><strong>Label</strong> — explanation</div></div>
  </div>
  ```
- **Callouts (exact CSS classes in `styles.css`):** `<div class="warn-note">`, `<div class="pro-note">`, `<div class="scenario-note">`.
- **Connect footer:** `<div class="connect-foot"><strong>මේ පරිච්ඡේදය සම්බන්ධ වන තැන්:</strong> …</div>` (SI) or `<div class="connect-foot"><strong>இந்த அத்தியாயத்துடன் தொடர்புடைய பகுதிகள்:</strong> …</div>` (TA).
- **Keyboard keys:** `<span class="kbd">F5</span>` (never `<code>F5</code>`).
- **Checklists:** `<ul class="checklist">`.
- **Figure captions:** `<figcaption class="shot-cap">…</figcaption>`.
- **Tables:** `<table class="data-table">` or `<table class="decision-table">` (no unnecessary inline style hacks).
- **Indic typography rule:** Never add inline `letter-spacing` or `text-transform: uppercase` to Sinhala or Tamil text.

