# User guide

Chavanni is an end-of-day portfolio tracker and tax worksheet. It keeps an append-only ledger of every transaction and shows where each figure comes from.

## Navigation, scope and privacy

- **Left rail:** **Portfolio** — Summary, Holdings, Quality, Look-through; **Operations** — Inbox, Reconcile; **Tax & System** — Tax, Settings. Counts and warning badges show items needing attention.
- **Scope bar:** choose **Family** or one PAN, and a bucket (`All`, `MFs`, `Stocks`, `ETFs`, `NPS`, `Fixed/Gold`). The selection stays visible across pages.
- **Privacy:** press `P` or use the privacy button to mask every rupee amount with fixed-width `₹ •••••` placeholders. PANs are always masked to `••••••XXXX`; an eye button reveals one PAN, while privacy mode hides all of them. NPS PRANs are masked the same way. Pickers show only labels and masked PANs.
- **Keyboard:** `Ctrl/Cmd+K` opens the command palette, `/` filters the active table, `?` shows shortcuts, `Esc` closes panels and dialogs, and `g` + `o/h/d/t/i/r/l/s` jumps to a screen.
- **Holding detail:** selecting a row opens a detail panel. On wide screens it sits beside the table; on narrow screens it becomes a modal slide-over. It shows tax class, valuation history, open FIFO lots, events, and actions such as **Enter cost & date**, **Edit**, and **Delete**.

## Importing statements

Supported files:

- Password-protected **CAMS / KFintech / MFCentral mutual-fund CAS PDFs** (use a detailed CAS, not a summary CAS; MFCentral supports Detailed CAS from 1 Jan 2023 onwards)
- **NSDL / CDSL demat CAS PDFs**
- **Zerodha Console Tradebook CSV/XLSX**
- **Groww Stocks Order History**, **Kotak Neo Transaction Statement**, **Kuvera Mutual Fund Trades** and **Upstox Equity Tradebook** CSV
- **INDmoney US Stocks Transaction Report** XLSX
- **Charles Schwab** brokerage history and Equity Awards transactions CSV ([what they add](#charles-schwab-files))
- **E\*TRADE** At Work Benefit History, Gains & Losses and Cash Transactions XLSX ([what they add](#etrade-files))
- **CDSL Easi DPC9 and UDiFF CSV**
- Universal **Chavanni CSV** and column-mapped CSV/Excel files

In **Inbox → Import**, preview files before anything is written. The preview groups rows as `+ New`, `= Duplicate`, `Already counted`, `≈ Settles existing broker trades`, `? Needs answer`, and `! Conflict`, and shows the account/PAN routing. Commit stays disabled until required answers are chosen.

- **Passwords:** saved CAS passwords are encrypted locally and can unlock later files. PDFs and workbooks are parsed in a bounded child process, so a bad or oversized file returns a plain error without taking the server down.
- **Duplicates and conflicts:** matching rows are detected across statements and files. Conflicts show old and new values; skipped conflict choices are remembered as "skipped before" on later imports. If a statement shows that an earlier one's transaction was reversed, such as a bounced SIP, the preview names it and importing takes it out. In a Zerodha tradebook, a row that repeats a trade ID is skipped only when its quantity and price match too; otherwise both rows are kept and the preview shows examples for you to check.
- **Account ownership:** a row belongs to the chosen PAN, else to the PAN in the file. Folio numbers, demat numbers, and PRANs are normalized. A real number owned by another single holder is refused with masked PANs; joint-holder rows go into the joint account. Made-up names held by another PAN get `<name>-<last4>`.
- **Depository statements and broker trades:** CDSL/NSDL rows are matched to broker trades for the same PAN and instrument within five calendar days. Statement balances add only units not already explained; a balance adding zero units is not a purchase. A sale with no earlier purchase is not treated as a zero-cost gain — it is listed as needing a cost, date, price, or earlier purchase.
- **Column matching:** map unknown CSV/Excel columns yourself. Saved mappings are reused when columns match. The preview counts and skips exact repeats that have a usable trade or transaction ID. It keeps other rows that share an ID and shows examples for you to check. It skips only when the column heading names a trade or transaction, such as Trade ID. Under an order ID or a plain reference number it keeps even identical rows, because equal fills can share one.

**Inbox → History** lists committed imports and lets you review, reverse (undo) an import, and re-read a saved file after a parser fix. Before reversing, it names the changes you made by hand that would be lost. If you don't keep statement files, preview the same file in **Import** and choose **Read this file again** there. Undo replays the remaining imports and preserves edits, deletions, and manual entries; new unmatched disposal units need confirmation. Imports from older versions or sharing an instrument with another import may not be undoable.

Removing a holding from Holdings does not make a later file re-add it. Tick **Ignore in future CAS / broker imports** to keep skipping it; restore ignored instruments under **Settings → Sync & Backups → Ignored Instruments**. Undo every import holding those rows (or enter the transaction by hand) to bring a removed holding back.

### Charles Schwab files

On Schwab's site, open **Accounts → History**. Choose your brokerage account, or **Equity Award Center** for stock awards, then the longest date range and all transaction types, and **Search → Export → CSV**. Upload both files as downloaded, in any order. Files may overlap. Keep the brokerage file's name: its last three account digits are only there, as in `Individual_XXX123_Transactions….csv`.

Trades, dividends and the tax taken from them are added. These are not, so enter them by hand. The preview names each row, and **Inbox → History → rows not added** keeps the list.

- **RSU vests:** add one **RSU vest** in the account the shares arrived in, with all the shares received after tax withholding. If the share split later, enter the count and price from before the split. A sale of award shares names its vests, and stays out of gains until they are recorded. Schwab's files don't list vests you haven't sold, so check them all against its **Equity Details** report, whose share counts and prices are after any split. To enter many at once, use the Chavanni CSV template with `RSU_VEST` rows in USD, account `EQUITY-AWARDS` and institution `Charles Schwab`. Add your PAN to those rows.
- **ESPP purchases:** add a buy, with the market value on the purchase date.
- **Transfers between your Schwab accounts:** add a **Transfer Out** and a **Transfer In** no more than 3 days apart. The vest date and cost move with the shares.
- **Splits:** record the split for the share, with the ratio from the company's announcement. The file shows only how many shares were added. Don't add those shares. If it has a **Cash In Lieu** row, enter a sale of the fraction it paid for. Check older rows of that share, as a later download may show them in split-adjusted shares.
- **Interest and US tax on it:** the preview and History give the totals.
- **Special dividends,** and rows whose numbers don't agree. When one dividend or tax row of a share can't be used, the others it may belong with are left out too.

Brokerage sales and the Cash, Qualified and Non-Qualified dividend rows were built from public samples, not a real file. Check those against Schwab after importing.

Chavanni can't import Schwab's **Equity Details** or **Positions** reports, or its JSON and XML files. Two of one person's brokerage accounts that end in the same three digits are read as one account. If two files each hold only part of the same day, an equal trade in the second can be taken for a repeat, so download whole days.

### Interactive Brokers (IBKR) files

In IBKR Client Portal, open **Performance & Reports → Statements → Activity**. Export **Annual** (one file per past calendar year) or a **Custom Date Range** (up to 365 days) as **CSV**, and upload each file as downloaded. Export one account per CSV.

Stock and ETF trades in **USD** (`Order` summary rows, or `Trade` rows if no `Order` rows exist), dividends paired with withholding tax (including reversal/corrected-rate rows), and long USD `Open Positions` summaries (when the statement `Period` end date is present) are added. Non-USD rows (EUR, GBP, etc.), short positions, positive commission rebates, special trade codes (`Ca`, `A`, `Ex`), corporate actions, non-equity trades (such as options or forex), unmatched or negative-netting withholding tax rows, and dividends whose tax country isn't clear are listed in the import notices for you to check or enter by hand.

Flex Query XML/CSV files are not supported in this version.

### E\*TRADE files

On E\*TRADE's site, open **At Work → My Account** and download these Excel files:

| File | Where | What it adds |
| --- | --- | --- |
| `BenefitHistory.xlsx` | **Benefit History → Download Expanded** | RSU vests and ESPP purchases |
| `G&L_Expanded.xlsx` | **Gains & Losses → Download Expanded**, one for each year you sold | Sales of those shares |
| `Cash_Transactions_*.xlsx` | **Transactions / Cash** | Dividends and the US tax taken from them |

Upload them together, in any order. The files name no account, so each new upload asks whose they are.

- **Shares for tax:** a vest adds the shares you received. If Benefit History shows tax paid but not the shares kept back for it, the preview says so: if shares were sold for tax, import the Gains & Losses file or enter those sales by hand.
- **Sales:** Benefit History lists your sales but not what you got for them, so import Gains & Losses too. Until then, **Quality** says what's missing, and [later sales of that share are left out of gains](tax-rules.md#foreign-shares-and-dividends).
- **Dividends:** the cash file names the company, not the ticker, so the app may ask which holding it is. For a reinvested dividend, enter the shares it bought by hand. Wires and other cash movements are skipped.
- **Not supported:** stock options. `ByBenefitType.xlsx`, statement PDFs and trade confirmations can't be imported, and the app says what to download instead.

## Holdings, lots and manual entries

**Holdings** has three views:

- **Positions** — current holdings with weight, units, average cost, price/NAV, and market value.
- **Open lots** — FIFO lots with acquisition date, units, cost, and holding term.
- **Ledger events** — every transaction, edit, and reversal in the append-only ledger.

**Add transaction / asset** records buys, sells, opening balances, dividends, interest, splits, bonuses, EPF/PPF deposits and withdrawals, SGB issues, transfers, and stated balances. Forms show only event types valid for the chosen asset kind. Numbers use plain ASCII decimals; dates are `YYYY-MM-DD` and not in the future (IST).

### Bonds and debentures

Choose **Stock** and enter the bond's Indian ISIN. **Event type** then also offers:

- **Interest:** enter what you received.
- **Principal repayment:** for a bond that pays back part of its principal by cutting the face value of each unit, such as from ₹1,000 to ₹500. Enter the first day it traded at the lower face value, the principal you received, and the face value of one unit before and after. Your units and purchase dates stay the same, and the cost of each purchase falls in the same proportion. If two people or two demat accounts hold the bond, add what each one received. For units transferred in after a repayment, enter only the cost left after it.

If the issuer took back some of your units instead, or repaid the bond in full, add a **Sell**. Chavanni lists repayments and sales of bonds under **Tax → Realized gains** with their cost and gain, but you need to work out the tax yourself.

In a **Chavanni CSV**, use `event_type=PRINCIPAL_REPAYMENT` with `amount`, `face_value_before` and `face_value_after`.

### Shares in US dollars

For a US share or ETF, choose **Currency: USD ($)** and give its ticker, so its price can be fetched.

- **Dividend:** enter the amount before foreign tax, then the tax withheld, its date and country.
- **RSU vest** (asset kind **Stock**): enter **Shares vested** and **Market value per share**. Under **Tax at vest**, choose **Shares withheld for tax (never issued)** to add only the shares you received, or **Shares sold to cover tax** to add them all along with that sale.
- **ESPP purchase:** add a **Buy** at the market value on the purchase date, not the discounted price. **Full market value per share used for salary tax (₹)** is optional, but without it Chavanni treats this as an ordinary purchase, and you may need to confirm **Company share** in **Quality**.
- **Prices:** US closing prices are fetched daily unless **Per-holding price lookups** is off. To type one, open the holding and press **Set price** or **Enter price by hand**. This also works for Indian shares, ETFs, mutual funds and SGBs.

To enter the same thing again, open the holding and press **Duplicate** on a transaction. The form opens with the account and amounts filled in, one month later. Prices are left blank, and so are a mutual fund's units, because those differ from day to day. For EPF, PPF and fixed deposits, **Repeat every month until** adds a contribution or interest on several dates in one go; press a date to leave it out. When you start from **Duplicate**, dates on which that account already has the same type of entry are skipped.

**Fixed deposits:** Select **Fixed Deposit**. Enter the optional FD account or receipt reference to distinguish deposits under the same bank account, along with optional annual interest rate and maturity date. Use the same owner and account for later entries. Give each deposit without a reference a distinct name (do not reuse the name of a closed deposit without a reference). Record the principal as `CONTRIBUTION`, interest retained in the deposit as `INTEREST`, and money taken out as `WITHDRAWAL`. At maturity, record any final interest credit separately, then withdraw the recorded balance.

Open the holding to see recorded principal, credited interest, withdrawals, and the current balance. **Edit FD details** updates the reference, annual rate, maturity date, or **When bank credits interest**. This setting describes credit timing; it does not estimate compounding or accrued interest. Recorded movements determine the balance; an overdue monthly or quarterly credit marks the balance estimated and excludes it from XIRR and TWR. Choose **Monthly** or **Quarterly** when the bank credits interest on that schedule; these choices need no maturity date. If the bank pays all the interest when the deposit matures, choose **At maturity** (this needs a maturity date). After 61 days without a monthly credit or 122 days without a quarterly credit, **Quality** warns that interest records may be incomplete. When payout is unspecified, the existing 395-day check applies; if the deposit has no interest credit yet, the timer starts at its opening contribution. **At maturity** keeps the 395-day limit for marking the holding estimated and excluding it from XIRR and TWR, with no missing-interest warning in **Quality** before maturity. A later credit resets the freshness check. If the maturity date has passed and the deposit is still open, **Quality** asks for the closing transactions or a corrected maturity date. A deposit renewed under the same reference starts as **Unspecified** again. FD interest appears in Income only when an `INTEREST` credit is recorded (accrued-only interest and TDS are not modeled). For interest the bank pays into savings, record an `INTEREST` credit on the FD and an equal-amount same-day `WITHDRAWAL` from it. Do not enter the same interest again as a separate savings interest credit.

For **Chavanni CSV** (column-mapped CSV/XLSX is not supported for FDs), add the optional `fd_reference` column and use the same reference and bank account on each row. Keep leading zeros in the reference. Use `kind=fixed_deposit`, an explicit INR `amount`, and blank ISIN and ticker fields. Quantity and price can be blank or set to `1`. An updated file can include previous entries. The preview skips exact matches and flags changed same-day amounts for review.

```csv
account,pan,kind,name,event_type,trade_date,amount,fd_reference
Example Bank,ABCDE1234F,fixed_deposit,Example Bank FD 1,CONTRIBUTION,2026-04-10,100000.00,FD-0001
Example Bank,ABCDE1234F,fixed_deposit,Example Bank FD 1,INTEREST,2026-07-10,1750.00,FD-0001
Example Bank,ABCDE1234F,fixed_deposit,Example Bank FD 2,VALUATION,2026-07-10,52000.00,FD-0002
```

To track an FD by bank-reported balances, use `event_type=VALUATION` in the same CSV. Enter the statement date in `trade_date` and the balance in `amount`. The shared template includes optional columns for the reported principal, rate, opening date, maturity date, and projected maturity value. Each snapshot states its own terms. Import a corrected row to revise a snapshot on the same date.

Open a summary FD from **Holdings → Fixed/Gold** to see the reported balance, date, and snapshot history. The balance counts toward net worth. Invested capital, gain, and returns use holdings with transaction histories. An open summary FD is flagged when its reported maturity passes or its latest balance is at least 395 days old. Use distinct deposit names or receipt references when tracking separate summary and detailed FDs in the same account.

If an entry, edit, or delete would leave a sale larger than the recorded holdings on that date, the app shows the shortfall and asks for confirmation. You can store it anyway and import the missing purchase later. Each open form uses an idempotency key, so retrying a save after a lost connection is safe.

**Corporate actions** are recorded on a holding: bonus, split/consolidation, demerger, merger (shares only), and ISIN change. **NPS** has a dedicated panel on Holdings; see [NPS](nps.md).

**Same security, shown twice:** a broker file without ISINs saves a bond or share as its own holding, so a statement that has the ISIN adds a second one. Open the holding without an ISIN, choose **Same security → Link to a holding with an ISIN**, pick the other one, and check the units and cost before and after in **Inbox → To review**. Approving shows them as one holding and changes no transaction. You can undo it from the Inbox or from the holding's details. If both already have the same trade in the same account, delete one copy first.

## Quality and Reconcile

- **Quality** collects everything that makes a figure estimated, unknown, or incomplete: missing or stale prices, unknown cost or purchase date, statement mismatches, unverified demat/folio links, damaged or stale statements, feed problems, and backup issues. Each item states how many items and how much value are affected and links to the fix.
- Figures share four quality states: `exact`, `estimated`, `unknown`, and `incomplete`. Unavailable values show `—`, never `₹0`. A statement value or date is never presented as a known cost or purchase date.
- **Reconcile** compares statement balances with the replayed ledger at the statement date. Rows show `match`, `mismatch`, or `can't compare` (for example two demats with different dates or missing purchases). Before any statements exist it shows a neutral "Nothing checked yet". A note appears when a broker marked as settling in a demat that isn't in Chavanni holds units that your only demat's statement may already include.

## Summary and look-through

- **Summary:** net worth, invested capital, unrealized P&L, **Portfolio TWR** against **Nifty 50 TRI** (shown as percentage points), **XIRR · your money**, asset/market-cap mix, and freshness notes. Proactive notes flag look-through coverage, Regular-plan funds, tax-harvesting room, and lots approaching long-term treatment; snoozed notes reappear if the issue changes or grows.
- **Look-through:** combines direct shares with ETF/mutual-fund disclosures to show company exposure by ISIN (expand any company row for the exact amount held directly and through each fund or ETF), each covered fund or ETF's top holdings and sector mix (expand any row in **Fund & ETF look-through**), effective stock count (`1 / Σw²`), top-10 concentration, pairwise fund and ETF overlap (using SEBI's Feb-2026 mutual-fund formula `Σ min(wA, wB)`, hedged equity excluded; viewable as a matrix or ranked **Top pairs**), sector/market-cap splits, and a Direct vs Regular plan audit: the yearly extra cost of each Regular plan from published expense ratios.
- Coverage includes only what a disclosure actually lists: base is shares, ETFs, and funds at market value; SGB, EPF, PPF, bonds (also ones your broker lists as shares), and other assets are left out. Partial disclosure stays uncovered rather than being called cash or debt. Uncovered holdings are listed with a reason (`no_disclosure`, `disclosure_stale`, `not_equity`, `unknown_class`, `partial_disclosure`, `price_missing`, and so on).

## Tax

The **Tax** screen is per person and financial year, with three tabs, and a fourth for foreign shares:

- **Realized gains:** FIFO gains by section and rate (equity LTCG/STCG, specified funds, other assets) with grandfathering at 31 Jan 2018 and the 23 July 2024 rate split. Incomplete sales are listed separately with what is missing. The Schedule 112A CSV is downloadable from this tab.
- **Tax harvesting:** gain and loss options to discuss, with offsetting and exemption headroom. Restricted or unverified items say why. Mutual fund options show the fund's published exit-load terms, which the estimate doesn't include. Nothing is written to the ledger until you record a sale.
- **Dividends & Interest:** dividend and interest income by the five Form ITR-2 periods, including EPF/PPF interest rules and years not yet covered by a checked form.
  - **Dividends announced on shares you held** lists dividends from NSE's daily files, for shares you held the day before the ex-date. It isn't limited to the chosen year. When the money arrives, enter the date received, change the amount before TDS if needed, and add one or several at once. A final dividend may still need shareholder approval, so don't add it early.
  - Rows already in your ledger are marked **Recorded** and hidden. **Possibly recorded** shows the dividend that may be the same one, and asks you to confirm before adding another. You can dismiss a row and bring it back.
  - `—` means the units or the amount aren't certain, and the row says why. A demat statement dated after the ex-date, for example, doesn't show what you held before it.
  - The list starts from the first daily file read after you update, and shows that date. It leaves out fund IDCW, REITs and InvITs, foreign shares, and shares listed only on BSE.
- **Foreign assets:** shown when the person has foreign activity in the financial year or in the calendar year that Schedule FA covers. It has Schedule FA table A3, by calendar year, and foreign dividends and tax by country for Form 67, or Form 44 from FY 2026-27. What's missing is listed. **Get missing prices** asks Yahoo Finance for them, including for shares you've sold. Everything here is marked **Not verified**; see [the rules](tax-rules.md#schedule-fa-and-foreign-tax-worksheets).

With foreign shares, the screen asks whether the person was resident and ordinarily resident in India that year. Foreign gains, dividends and Schedule FA figures are left out until you answer **Yes**, and each year is answered on its own. [Which of them are worked out](tax-rules.md#foreign-shares-and-dividends) is in the tax rules.

**Download tax pack** creates one zip for the selected PAN and FY: a printable `summary.html`, gains and Schedule 112A CSVs, income and dividend CSVs, sales left out, accounts/statements, rules, and tax totals. It downloads even when incomplete, and names missing items and unverified figures on the cover. When the year has them, it also has `foreign_sales.csv`, `foreign_dividends.csv`, `schedule_fa.csv` and `foreign_tax.csv`.

The screen permanently shows the rules-checked date and: *"Estimate, not tax advice. Rules checked against published sources on <date>. Not reviewed by a tax professional."* The estimate leaves out surcharge, cess, slab-dependent gains, loss carry-forward, and some other adjustments unless stated. Chavanni does not file returns, connect to brokers, or execute trades.

See [Tax rules](tax-rules.md) and [Tax examples](tax-examples.md).

## Settings

- **General:** choose a theme and light, dark or system mode, and restore dismissed or snoozed margin notes.
- **Family & PANs:** add or rename PANs, choose the primary PAN, manage account ownership, and link broker accounts to a demat or (per fund) to a folio, or mark them separate.
- **Sync & Backups:** per-feed schedules and enable/disable controls, staleness thresholds (see [Configuration](operations.md#configuration-configtoml) for `config.toml` precedence), per-holding price lookups, exchange rates, backup and restore, second backup folder (with optional encryption), encrypted full backup download, whether to keep original statements, and ignored instruments.
- **Extensions:** manage the built-in corporate-action proposer, bundled and custom broker recipes, and sandboxed WASM plugins.
- **Security & Secrets:** passkeys, recovery key regeneration, active sessions, and encrypted secrets (saved CAS passwords).
- **Connected apps & AI:** create, pause, and revoke scoped Bearer tokens (default 365-day expiry, optional PAN limits) for REST and MCP clients, configure opt-in CAS auto-apply, and copy local stdio client configuration.

**Exchange rates:** foreign shares use State Bank of India's TT buying rate for US dollars, downloaded once you have a foreign trade. Under **Settings → Sync & Backups → Exchange Rates (USD → INR)** you can check the rate for a date, or type one by hand, which replaces SBI's for that date. A day with no rate uses one from up to 7 days before. For tax, if SBI's published rates don't reach the day, because it is before their first or after their latest, type the rate for the exact date the app asks for, such as a month-end.

**Appearance:** pick one of seven themes (Passbook, Graphite, Quartz, Glaze, Lime, Sodium, High contrast) and light, dark or system from **Settings → General**, the Theme button in the top bar, or the command palette. The choice is kept in this browser; see [Design system](design-system.md#themes).
