<p align="center">
  <img src="assets/CBPOS_Banner.png" alt="CB POS Banner" width="600"/>
</p>

<h1 align="center">CB POS</h1>
<h3 align="center">Free Point of Sale Software for Sri Lankan Retail</h3>

<p align="center">
  <strong>Built by <a href="https://ceybyte.com">Ceylon Byte</a> for Sri Lankan shop owners.</strong><br/>
  Grocery, pharmacy, hardware, clothing, electronics — any retail shop.
</p>

<p align="center">
  <a href="https://github.com/ceybyte/cbpos-releases/releases/latest"><img src="https://img.shields.io/github/v/release/ceybyte/cbpos-releases?style=for-the-badge&color=00BCEB&label=Latest%20Version" alt="Latest Release"/></a>
  <img src="https://img.shields.io/badge/Platform-Windows%2010+-0078D6?style=for-the-badge&logo=windows&logoColor=white" alt="Windows 10+"/>
  <img src="https://img.shields.io/badge/Price-Free-2E8B57?style=for-the-badge" alt="Free"/>
  <img src="https://img.shields.io/badge/Languages-EN%20%7C%20%E0%B7%83%E0%B7%92%E0%B6%82%E0%B7%84%E0%B6%BD%20%7C%20%E0%AE%A4%E0%AE%AE%E0%AE%BF%E0%AE%B4%E0%AF%8D-FF6B35?style=for-the-badge" alt="Trilingual"/>
</p>

<p align="center">
  <a href="#-download--install">Download</a> &nbsp;&bull;&nbsp;
  <a href="#-features">Features</a> &nbsp;&bull;&nbsp;
  <a href="#-getting-started">Getting Started</a> &nbsp;&bull;&nbsp;
  <a href="#-faq">FAQ</a> &nbsp;&bull;&nbsp;
  <a href="#-support">Support</a>
</p>

---

## Why CB POS?

Running a shop in Sri Lanka shouldn't require expensive software or an IT department. CB POS gives you everything you need to manage your sales, stock, and customers — **completely free**, no hidden charges, no monthly fees, no internet required.

Whether you run a *sathosa*, a pharmacy in Kandy, a hardware store in Galle, or a clothing shop in Colombo — CB POS is built for **your** business.

---

## Screenshots

<!-- Replace these with actual screenshot paths when available -->
<p align="center">
  <img src="assets/screenshots/sales-screen.png" alt="Sales Screen" width="45%"/>
  &nbsp;&nbsp;
  <img src="assets/screenshots/dashboard.png" alt="Dashboard" width="45%"/>
</p>
<p align="center">
  <img src="assets/screenshots/inventory.png" alt="Inventory Management" width="45%"/>
  &nbsp;&nbsp;
  <img src="assets/screenshots/receipt-print.png" alt="Receipt Printing" width="45%"/>
</p>

---

## Features

### Fast Checkout
- **Instant barcode scanning** — scan and sell in under a second
- **Keyboard shortcuts** for everything — your cashier never needs to touch the mouse
- **Hold, recall & autosave bills** — switch between customers without losing their cart, with automatic power-cut bill recovery
- **Multi-payment** — cash, card, credit, or split payments

### Inventory Management
- Track stock levels in real time
- **Batch & expiry tracking (FEFO)** — track batch numbers, expiry alerts, and sell earliest-expiring stock first
- **Weighted items** — sell by kg with 3-decimal precision (rice, vegetables, spices)
- **Composite items** — bundle products together (gift packs, combo deals)
- **Purchase orders & GRNs** — purchase-unit conversion (case/pack → unit) with automatic AVCO cost and stock updates
- **Price lists & daily price board** — tiered pricing, bulk updates, and instant barcode label printing
- Low stock & expiring batch alerts on your dashboard
- Full stock adjustment history with reasons

### Warranty & Repairs
- Warranty policies and automatic per-unit serial registration on sale
- Lookup by serial, phone, or receipt number
- Warranty claims board, repair/replacement resolution, and supplier RMA waybills
- Extended warranty plans and warranty reports

### Customer & Credit Book
- Customer database with purchase history
- **Credit book** — track customer credit balances and payments (the "poth" system, digitized)
- Customer statements for settlement

### Receipt Printing
- Direct thermal printer support (ESC/POS) — no drivers to install
- **Print in Sinhala, Tamil, or English** — choose receipt language independently from the app language
- Barcode label printing for your products

### Trilingual — English, සිංහල, தமிழ்
- Full Sinhala and Tamil interface translation
- Switch language cleanly — prompts to restart the application to apply the chosen locale across all screens
- Your staff can work in the language they're comfortable with

### Reports & Dashboard
- **Reports Catalog Hub with 23 reports** — sales, inventory, financial, tax, audit, credit aging, and warranty reports
- Top-selling products, sales by product, category breakdown, and discounts/overrides
- Unified Corporate Navy exports to **Excel, CSV, or PDF**, plus redesigned email report sending
- Real-time dashboard with date filters and today's KPIs

### Security & Staff Management
- **Role-based access** — Admin, Manager, Cashier with different permissions
- Manager override for restricted actions (voids, refunds, price changes)
- Shift management with opening/closing float
- Complete audit trail — every void, refund, and price change is logged

### Sri Lankan Tax Compliance
- Built-in **VAT (18%)** and **SSCL (2.5%)** backward calculation from MRP (disabled by default until "VAT registered" is enabled in Settings > Tax)
- Tax invoice generation (statutory 2026 mandate compliant: YYMMM_QQQQ_XXXXX serial, mandatory particulars, ORIGINAL / COPY ONLY markings)
- Tax-exempt categories (pharmaceuticals, essentials)
- Tax filing summary reports for your accountant

### Works Offline-First
- **No continuous internet required.** Everything runs locally on your computer.
- Local SQLite database — your data stays on your machine
- No cloud subscriptions, no mandatory servers, no downtime
- Optional startup update check (checks for new releases; can be disabled in Settings > System)

---

## Download & Install

### System Requirements

| Requirement | Minimum |
|---|---|
| **Operating System** | Windows 10 (64-bit) or later |
| **RAM** | 4 GB |
| **Disk Space** | 200 MB |
| **Screen Resolution** | 1024 x 768 |
| **Optional Hardware** | USB barcode scanner, ESC/POS thermal printer |

### Installation Steps

1. **Download** the latest installer from the [Releases page](https://github.com/ceybyte/cbpos-releases/releases/latest)
2. **Run** the downloaded `.exe` installer
3. **Follow** the setup wizard — click Next a few times, that's it
4. **Launch** CB POS from your desktop shortcut

> **Windows SmartScreen Warning:** Since CB POS is new software, Windows may show a "Windows protected your PC" message. Click **"More info"** then **"Run anyway"**. This is normal for new applications and will go away as the software gains more users.

No special software needed. No Python, no databases, no command line — just download, install, and start selling.

### Corresponding Source Code (GNU GPLv3)

CB POS is free and open-source software licensed under the GNU General Public License version 3 (GPLv3). In accordance with the GNU GPLv3:
- The complete corresponding source code for each release is published under the matching version tag at [https://github.com/HMAHD/CB-POS/tags](https://github.com/HMAHD/CB-POS/tags) (e.g. `https://github.com/HMAHD/CB-POS/tree/v<version>`). The primary source repository is [`https://github.com/HMAHD/CB-POS`](https://github.com/HMAHD/CB-POS).
- The `ceybyte/cbpos-releases` repository distributes Windows installer binaries and release manifests only. The corresponding source code is maintained and published in the primary `HMAHD/CB-POS` repository.
- Every release build includes all scripts and configuration needed to generate the binary.


---

## Getting Started

### First Launch

1. **Complete the Setup Wizard** on first launch to configure your shop details, receipt printer, and choose your admin PIN.

2. **Login** with your admin account:
   - Username: `admin`
   - PIN: Use the admin PIN you chose in the Setup Wizard. The demo data also has Manager (5678) and Cashier (0000) users for trying things out. Change or deactivate them before real use.

3. **Set up your shop** — go to Settings > Shop Info and enter your:
   - Shop name
   - Address and phone number
   - VAT/TIN number (if registered)
   - Preferred language

4. **Add your products** — go to Management > Inventory:
   - Add products one by one, or
   - Import from a CSV/Excel file if you have a product list

5. **Connect your hardware** (optional):
   - Plug in your USB barcode scanner — it works automatically
   - Set up your thermal printer in Settings > Receipts (or Settings > Hardware)

6. **Create staff accounts** — go to Settings > Admin Tools:
   - Create Cashier accounts for your staff
   - Each person gets their own login and permissions

### You're Ready!

Start scanning items, processing sales, and printing receipts. CB POS is designed to be learned by doing — every screen is self-explanatory.

---

## What's Included

| Component | Description |
|---|---|
| **CB POS Application** | The full 64-bit Windows POS software with all features and shop presets |
| **User Guide (PDF)** | Complete A–Z manual in English (`UserGuide.pdf`), Sinhala (`UserGuide_si.pdf`), and Tamil (`UserGuide_ta.pdf`) — English bundled in the installer, all 3 downloadable from each GitHub Release |
| **Sample Data** | Demo products, customers, and sales to explore before adding your own |
| **Sinhala & Tamil Fonts** | Slimmed Noto Sans fonts for crisp trilingual display and vector PDF invoices |
| **Dark & Light Themes** | Choose the look that suits your shop |
| **Receipt Templates** | Pre-configured thermal receipt and Corporate Navy A4 templates |

---

## FAQ

**Is CB POS really free?**
Yes. Free to download, free to use, no trial period, no feature limits, no monthly fees. We build this to support Sri Lankan small businesses.

**Do I need internet to use CB POS?**
No. CB POS is offline-first. Your data is stored locally on your computer. Internet is only needed to download the installer and for an optional automatic check for software updates on startup (which can be turned off in Settings > System).

**Can I use it for my grocery/pharmacy/hardware/clothing shop?**
Yes. CB POS works for any retail shop. It supports barcoded items, weighted items (kg), and manual entry.

**What printers are supported?**
Any ESC/POS compatible thermal receipt printer connected via USB. Most 58mm and 80mm thermal printers sold in Sri Lanka work out of the box.

**Can my cashier use it in Sinhala?**
Yes. The full interface is available in Sinhala, Tamil, and English. You can even print receipts in a different language than the one your cashier uses.

**Is my data safe?**
Your data stays on your computer — it is never sent anywhere online. We recommend regular backups using the built-in backup feature.

**Can multiple cashiers use it at the same time?**
Yes. CB POS supports multi-terminal setups in two ways:
- **LAN Sync**: One machine acts as the Main PC / sync server, and secondary tills sync sales and stock changes over your local network.
- **Network Database Mode**: Terminals connect directly to a shared PostgreSQL database server, each with a unique Terminal ID (TERM-01, TERM-02, etc.).

*Note on updates:* In multi-terminal mode, update all machines together so database schemas and sync protocols remain aligned.

**I found a bug / I have a feature request.**
Open an [Issue](https://github.com/ceybyte/cbpos-releases/issues) on this repository, or contact us at [ceybyte.com](https://ceybyte.com). We read every message.

**Is this open source?**
Yes. CB POS is free and open source software licensed under the GNU General Public License v3.0 (GPLv3). Complete corresponding source code for each release is available at:
`https://github.com/HMAHD/CB-POS/tree/v{version}`

---

## Version History

See the [Releases page](https://github.com/ceybyte/cbpos-releases/releases) for the full changelog.

**Current Version: 1.5.0**
- **Warranty & Repairs** — policies, per-unit serial capture, claims board, supplier RMA waybills, extended plans, and 5 warranty reports
- **Batch & Expiry Tracking (FEFO)** — batch management, expiry alerts, and per-batch stock takes
- **Power-Cut Bill Autosave** — automatic cart recovery after unexpected shutdowns
- **Price Board & Purchase-Unit Conversion** — fast daily price updates, bulk adjustments, and pack-to-unit GRN receiving with AVCO
- **Feature Flags & Shop Presets** — tailor CB POS to your shop type
- **Reports Catalog Hub (23 Reports)** — unified Corporate Navy PDF/Excel/Print templates, Sales by Product, Discounts/Overrides, and redesigned Email Report dialog
- **HarfBuzz Vector Sinhala/Tamil PDFs** — crisp vector invoices, tax invoices, warranty certificates, and RMA waybills
- **64-bit Windows Installer & Trilingual User Guides** — native x64 installer with automatic upgrade support and A–Z `UserGuide.pdf` editions in English, Sinhala (`UserGuide_si.pdf`), and Tamil (`UserGuide_ta.pdf`)
- **Multi-Terminal LAN Sync & Statutory 2026 VAT Tax Invoice compliance**
- **Trilingual Interface (English, Sinhala, Tamil)** — 4,129 keys, 98% translated in Sinhala and Tamil
- **GPLv3 Open-Source Licensing** — About / Help dialogs and complete third-party notices

---

## Security

- Change default PINs immediately after installation
- Enable session timeout for unattended terminals
- Keep CB POS updated to the latest version

To report a security vulnerability, **do not** open a public issue. Contact us privately through [ceybyte.com](https://ceybyte.com). See our [Security Policy](SECURITY.md) for details.

---

## Support

| Channel | Details |
|---|---|
| **Website** | [ceybyte.com](https://ceybyte.com) |
| **GitHub Issues** | [Report a bug or request a feature](https://github.com/ceybyte/cbpos-releases/issues) |
| **Email** | Available on [ceybyte.com](https://ceybyte.com) |

---

<p align="center">
  <br/>
  <img src="assets/CBPOS_Logo.png" alt="CB POS Logo" width="80"/>
  <br/><br/>
  <strong>CB POS</strong> — Made in Sri Lanka, for Sri Lanka.<br/>
  <sub>Built with care by <a href="https://ceybyte.com">Ceylon Byte</a></sub><br/><br/>
  <sub>Copyright &copy; 2026 Ceylon Byte. All rights reserved.</sub>
</p>
