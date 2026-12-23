# Release পরীক্ষা-তালিকা (আপনার পরিবেশে করার ধাপ)

Branch: `remediation/s0-s1-password-safety-and-tests` (main থেকে ২৯ commit এগিয়ে, ৯৪ ফাইল)।
**main-এ push বা merge করলেই production-এ নিজে থেকে deploy হয়।** তাই নিচের ধাপ ১ থেকে ৭ শেষ না হলে merge করবেন না।
বিস্তারিত ও সীমা: `docs/RELEASE_PREPARATION.md`, `docs/REMEDIATION_MASTER_REPORT.md`। আমি production-এ কিছু চালাইনি।

## A. Merge-এর আগে (disposable কপিতে)

- [ ] **১. কপি বানান।** আসল backup থেকে একটি আলাদা VM বা server (production নয়)। এই কপিতে সব মহড়া হবে।
- [ ] **২. `update.sh` মহড়া।** কপিতে এই branch দিয়ে চালান।
  - panel, SMS modem, sender, noc service ও maintenance timer বন্ধ হয়ে আবার চালু হয় কি না দেখুন (বন্ধ থাকবে প্রায় ২ মিনিট + scan)।
  - PPPoE, FreeRADIUS, Caddy অক্ষত থাকে কি না দেখুন।
  - শেষে health check পাস করে কি না।
- [ ] **৩. TrxID backfill gate।** আউটপুটে gate খালি আসা চাই। একই bKash TrxID দুটি booking-এ থাকলে update থেমে আগের কোড ফিরিয়ে দেয় ও সারি দেখায় (`deploy/scan-trx-backfill.sql`)। সেই সারিগুলো আগে হাতে ঠিক করুন।
- [ ] **৪. আউটপুটে `WAIT`, `SKIP`, `c_warn` লাইন পড়ুন।** `WAIT` মানে কোনো constraint বসেনি কারণ কিছু সারি মেলেনি।
- [ ] **৫. মোট টাকা মেলান।** কপিতে Accounting > Reconcile একবার চালান, আর update-এর আগে ও পরে মোট (payments, ledger, balance) অফিসের জানা সংখ্যার সঙ্গে তুলনা করুন।
- [ ] **৬. আসল bKash নমুনা।** live gateway-এর কয়েকটি আসল TrxID ও আসল SMS-এর লেখা এনে দেখুন panel চিনতে পারে কি না। (আমার টেস্ট আমার লেখা নমুনায় চলেছে।)
- [ ] **৭. restore মহড়া।** কপিতে একটি আসল backup restore করে দেখুন:
  - ফলাফলে `lost-bookings-….txt` ও audit লাইন ফেরার কথা আসে কি না;
  - pending bKash তালিকা আসে কি না;
  - restore-এর সময় কত লাগে (audit log কপির সময় সহ)।

## B. Deploy-এর দিন

- [ ] **৮. নিজের backup নিন** এবং `/etc/isp-panel/panel.env`-এর একটি কপি রাখুন (encryption key এখানে)।
- [ ] **৯. শান্ত সময় বাছুন** (রাত, কম bKash payment)। বন্ধের সময়ের callback ব্যর্থ হয়, পরে ৫ মিনিটের check বা ৩ দিনের sweep ধরে।
- [ ] **১০. merge।** এটিই deploy চালু করে।
- [ ] **১১. update-এর আউটপুট পড়ুন** (`WAIT`, `SKIP`, `c_warn`)।

## C. Deploy-এর পরে

- [ ] **১২. Accounting > Reconcile** একবার চালিয়ে পড়ুন। **Voids** পাতা খুলে দেখুন।
- [ ] **১৩. Settings** যেকোনো পাতা ও dashboard-এ "NOT encrypted" সতর্কতা আছে কি না দেখুন। থাকলে server-এ `PANEL_SETTINGS_KEY` ও `python3-cryptography` ঠিক করুন।
- [ ] **১৪. অফিসের ফোন (bKash SMS):** forwarder app header পাঠাতে পারলে Settings > bKash SMS > "Switch to header mode", নতুন token `X-Token` header-এ বসান, একটি ছোট test payment পাঠান। না পারলে যেমন আছে থাকুক।
- [ ] **১৫. সীমা ঠিক করুন:** Settings > bKash SMS-এ প্রতি SMS ও দৈনিক সীমা (০ = সীমা নেই)। বয়স-পরীক্ষা ৪৮ ঘণ্টায় চালু থাকে।
- [ ] **১৬. log দেখুন:** service log-এ `swallowed in …` লাইন আসছে কি না (নতুন trace)। অল্প কিছু স্বাভাবিক, বারবার এলে জানান।
- [ ] **১৭. কর্মীদের জানান:** payment মুছে নয়, কারণসহ void হয়; payment entry শুধু Administrator; পুরোনো/ভবিষ্যৎ সময়ের বা সীমার বাইরের SMS "Needs a match"-এ অপেক্ষা করে; একই TrxID দুবার book হয় না।

## D. ফেরার পথ (সংক্ষেপে)

- কোড: import test, registry gate বা health check ব্যর্থ হলে `update.sh` নিজেই আগের কোড ফেরায়। আসল server-এ পরীক্ষিত নয়।
- void করার পর কোড ফেরাবেন না, আগে `payment_voids` দেখুন (পুরোনো কোড void-করা payment-কে স্বাভাবিক দেখাবে)।
- পুরো ফেরত: `/backups`-এ update-এর নেওয়া dump restore। এর পরের টাকা হারায়, তাই bank/bKash statement ও pending তালিকা মিলিয়ে নিন।
- Constraint: `ALTER TABLE … DROP CONSTRAINT <নাম>` (সাতটি, `deploy/guarded-constraints.sh`)।
- Durability: `SET GLOBAL innodb_flush_log_at_trx_commit = 2` ও `/etc/mysql/mariadb.conf.d/99-isp-radius.cnf`-এর এক লাইন।
- Header mode: "Allow the token in the address" (নতুন token হয়)।

## E. এখনও খোলা (merge আটকায় না)

N-03 অংশ ৫ (statement মেলানো), E12-এর বাকি অংশ, E19, E20, E23, E26, N-04, N-14-এর version pin, N-15-এর এক দিনের সীমা, U-02, U-10। অযাচাই: B3d, U-08, U-09। production-এ কিছুই যাচাই হয়নি।
