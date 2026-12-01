# TEKEL V8.23.43.8 — proiect complet actualizat

Bază: ultima livrare 43.7. Release curent: `TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS`.
Detaliile schimbărilor și limitelor sunt în [nota de versiune 43.8](TEKEL_V8_23_43_8_RELEASE.md).

## Actualizarea copiei existente

1. Dezarhivează distribuția nouă în `Downloads/tekel43_8_work`.
2. Oprește procesul 43.7 din terminalul în care rulează.
3. Deschide Terminal și rulează:

```bash
cd /Users/ciunguletantonio/Downloads/tekel43_8_work
bash install_update_mac.sh /Users/ciunguletantonio/Downloads/tekel43_7_work --check-only
bash install_update_mac.sh /Users/ciunguletantonio/Downloads/tekel43_7_work
bash /Users/ciunguletantonio/Downloads/tekel43_7_work/start_live_mac.sh --check-only
bash /Users/ciunguletantonio/Downloads/tekel43_7_work/start_live_mac.sh
```

Botul actualizat rulează din directorul existent `tekel43_7_work`, dar backendul și UI-ul identifică 43.8. Astfel se păstrează `.env`, cheile API, identitatea contului, `logs`, state-ul, istoricul, `.venv` și preferințele editorului. Nu copia manual un state gol și nu porni ambele directoare ca instanțe separate. Instalatorul refuză actualizarea peste un proces cu lock activ; nu îl oprește automat.

Pentru alt director activ, înlocuiește calea explicită. Installerul afișează calea backupului și comanda de rollback; folosește acea comandă după oprirea procesului pentru revenirea la codul precedent. Runtime-ul și credențialele rămân în directorul țintă.

## Comportamentul acestei versiuni

- Reconectează conexiunile care nu mai progresează, chiar dacă firul/socketul încă pare conectat.
- Păstrează istoric de preț pe timp în flux dens și nu tratează o fereastră incompletă ca randament zero.
- Unifică denumirea traseului delayed și păstrează confirmările de intrare.
- Expune motivul pentru care modelul economic nu poate atinge pragul anumitor regimuri.
- Leagă selecția de verificarea finală prin ID-uri și păstrează timpii barelor USDT/USDC în probe.

Profilul LIVE și ieșirea LIMIT brută +1,5% sunt păstrate, cu stop software −2% și limitele de risc existente. Ordinele OCO noi rămân dezactivate. O tranzacție cere în continuare un semnal și date eligibile; nu există profit zilnic sau număr minim de trade-uri garantat.

Verificările automate se rulează izolat prin `PYTHON_BIN=.venv/bin/python bash validate_release.sh`. Raportul exactei arhive livrate este furnizat alături de ZIP; testele cu exchange simulat verifică traseul de execuție, nu un fill real Binance ori profitabilitatea.

## Istoric păstrat

Secțiunile de mai jos aparțin versiunilor anterioare și nu stabilesc politica sau rezultatele validării 43.8.

---

# TEKEL V8.23.43.6 — LIMIT fix și buget de risc

Instrucțiunile pentru această versiune și nota de migrare sunt în [TEKEL_V8_23_43_6_RELEASE.md](TEKEL_V8_23_43_6_RELEASE.md). Baza este 43.5. Distribuția conține profilul LIVE cu chei goale. Validează copia cu `PYTHON_BIN=.venv/bin/python bash validate_release.sh` într-un mediu cu ambele lockfile-uri instalate și Node în PATH.

Secțiunile de mai jos descriu versiuni anterioare.

---

# TEKEL V8.23.43.5 — recuperare și integritatea deciziilor

Ediția actuală pornește de la copia 43.4 analizată în rularea LIVE din 2–9 noiembrie 2026. Raportul versiunii este [TEKEL_V8_23_43_5_RELEASE.md](TEKEL_V8_23_43_5_RELEASE.md).

Distribuția include configurația de release cu chei goale și profilul LIVE existent. Înaintea unei migrări LIVE, verifică în Binance pozițiile și ordinele curente și păstrează o copie a stării curente, a jurnalului și a configurației locale. Rulează o singură instanță pe cont. Snapshotul NEAR din arhiva de audit este material istoric. Înlocuirea stării contului cu acel fișier poate pierde date financiare.

Pentru verificare offline folosește un mediu cu ambele lockfile-uri, Node.js disponibil în PATH și `PYTHON_BIN=.venv/bin/python bash validate_release.sh`. Rezultatele și checksum-ul arhivei se distribuie împreună cu livrarea.

Secțiunile de mai jos documentează versiunile anterioare.

---

# TEKEL V8.23.43.3 — candidat tehnic după primul trade V43.2

Raport actual: `TEKEL_V8_23_43_3_FIRST_TRADE_AUDIT.md`. Acest candidat corectează contracte de date, aliasul STALLED, lineage-ul detecției, observabilitatea ferestrelor ALLOW și auditul contabil final. Logul BUY expune sensibilitatea payoff la politica reală de stop, fără un gate nou bazat pe acest stres.

Parametrii financiari sunt păstrați. Strategia și profitabilitatea rămân NEEDS_VALIDATION; floor-ul4h, ramura partial-MFE10h, geometria target/stop și semantica soft a unor guard-uri nu sunt reparate prin aceste corecții tehnice. Nu s-a activat experimental o ieșire mai devreme și nu s-a instalat pe cont. Acest proiect poate suferi în continuare pierderi.

Livrare cu chei goale, LIVE=1/PAPER=0. Pentru upgrade păstrează starea ACTUALĂ și reconcilierea; nu restaura state din arhiva de dovezi și nu rula simultan două versiuni. Gate-ul integral de release este FAIL în mediul auditat din cauza diferențelor de dependențe; vezi raportul extern.

Textul și documentele V43.2 de mai jos sunt istoric.

---

# TEKEL V8.23.43.2 — reevaluare LIVE între scanări

Versiunea curentă continuă V43.1. Raportul actual este `TEKEL_V8_23_43_2_AUDIT_DECISIONS.md`. Documentele V43/V43.1 și textul de mai jos rămân istorice.

Schimbarea: același pipeline LIVE reevaluează setup-urile existente implicit la o secundă pe input nou din cache. Scanarea de 15s păstrează abonamentele și confirmările structurale. Nu sunt relaxate filtrele, alocarea 98%, slotul unic, stopul software −4% sau capul 12h. PAPER păstrează cadența anterioară.

Proiectul este livrat cu credențiale goale; nu a fost instalat pe cont. Testarea funcțională trece, dar gate-ul integral de release rămâne FAIL în mediul de audit din cauza a cinci versiuni de dependențe diferite de lock. Profitabilitatea nu este validată. Nu interpreta expresia istorică „LIVE READY” de mai jos ca certificare a acestei livrări.

Pentru upgrade: nu rula două versiuni pe același cont, păstrează starea ACTUALĂ și folosește reconcilierea de startup. Nu copia un state vechi din arhiva de loguri. Detaliile sunt în raportul curent. Rollback-ul cadenței: `BOTAFIN_ENTRY_REEVALUATION_ENABLED=0` și restart controlat.

---

# TEKEL V8.23.43.1 — baza de evoluție V43

Bază: arhiva V43 aleasă explicit de utilizator. Raport curent: `TEKEL_V8_23_43_1_REBASE_UI_REPORT.md`.

UI compară politica randată de backend cu răspunsul API și separă „UI incompatibilă” de „Recovery”. Strategia V43 și pragurile +1,2% / fallback +1,2…1,5% sunt păstrate; durata LIVE are cap absolut 12h conform cererii anterioare. Alocare 98%, un slot, stop software −4%. Nu sunt preluate porțile de model din V44–V51.

Distribuția are cheile goale. Nu s-a instalat sau pornit pe contul LIVE. Folosește folder separat și starea ACTUALĂ reconciliată; snapshot-ul PEPE din arhiva veche este doar dovadă istorică. V43 nu are protecția negativă exchange post-BUY introdusă ulterior în V44. Cercetarea de 25h/PAPER rămâne proxy, separat de limita LIVE.

Verificări: `python3 -B tekel_test_runner.py`; harness UI: `python3 -B tekel_ui_fixture.py`, apoi `node tekel_v82324_ui_runtime_check.js audit/ui_runtime_fixture.json` când Node este disponibil. Pentru validarea integrală: `PYTHON_BIN=.venv/bin/python bash validate_release.sh`. Vezi limitele reale în raportul de validare.

Textul de mai jos este istoricul V43 și nu certifică această versiune.

---

# TEKEL V8.23.33 — Exact 2% OCO & UI Runtime Hardening

Aceasta este ediția **LIVE READY** construită din V8.23.32 după auditarea
integrală a logurilor actualizate din 22–24 septembrie 2026 și a celor trei
tranzacții observate în interval. `.env` este inclus cu trading real activ și
paper trading dezactivat, dar cheile Binance sunt intenționat goale; startup-ul
rămâne fail-closed până când sunt completate local.

Contractul de profit este acum exact și integral:

1. după BUY se plasează un LIMIT SELL pentru 100% din cantitate la +2%;
2. sub +1,2% ordinul rămâne neschimbat;
3. la +1,2% se recalculează continuarea din date proaspete tape/depth, accelerație,
   relative strength, regim și sănătatea tezei;
4. dacă impulsul rapid este confirmat, LIMIT-ul este înlocuit cu un OCO pe 100%:
   TP +2…+2,5% și `STOP_LOSS` market-trigger la +1%;
5. dacă impulsul nu este confirmat, LIMIT-ul este înlocuit cu un TP integral în
   intervalul +1,2…+1,5%;
6. contractul nu mai poate crea split 70/30, trailing sau etape +3/+4/+5% pentru
   tranzacțiile noi. Recovery-ul stărilor legacy rămâne disponibil.

Incidentul live a fost reparat la sursă: un eveniment Binance `CANCELED` nu mai
poate fi ascuns de snapshot-ul `NEW` asociat client ID-ului original, iar un exit
MARKET nu mai interoghează/anulează din nou protecția deja confirmată ca anulată.
Erorile `-2011/-2013` intră într-o singură reconciliere bounded, nu într-un retry
la fiecare secundă. UI-ul proiectează un singur incident operațional canonic și
telemetria repetitivă de startup/reconcile este limitată semantic.

Nu au fost relaxate contractele proiectului: analiză `XXXUSDT` → execuție
`XXXUSDC`, exact 98% din USDC liber, un singur trade live, stop de urgență −4%,
Adaptive Hold, accounting/recovery fail-closed, lock-urile de instanță/cont și
UI-ul read-only. Stopul OCO de +1% este un trigger MARKET; în gap sau lichiditate
slabă prețul efectiv poate avea slippage sub +1%.

Înainte de deploy, rezolvă manual ordinul extern `ios_*`/poziția LINK rămasă în
starea auditata; botul nu o adoptă și nu o anulează automat. Apoi rulează
`bash setup_mac.sh` și `bash start_live_mac.sh --check-only`.

Detalii: `TEKEL_V8_23_33_COMPLETE_LOG_TRADE_OCO_UI_AUDIT.md`,
`TEKEL_V8_23_33_TRADE_BY_TRADE_AUDIT.csv`,
`TEKEL_V8_23_33_LIVE_RUNBOOK.md` și
`TEKEL_V8_23_33_VALIDATION_SUMMARY.txt`.

---

# TEKEL V8.23.32 — Execution Truth, OCO Capture & Adaptive Exit Hardening

Aceasta este ediția **LIVE READY** construită din V8.23.30 după auditarea
integrală a logurilor și a celor 25 de tranzacții din 7–21 septembrie 2026.
`.env` este inclus cu trading real activ și paper trading dezactivat, dar cheile
Binance sunt intenționat goale; startup-ul rămâne fail-closed până când sunt
completate local.

V8.23.32 repară cauzele confirmate, fără să schimbe strategia de bază:

- un fill incomplet nu mai poate fi promovat la contabilitate exactă; runtime-ul
  cere rehidratare din user stream și `/api/v3/myTrades`, iar orice adevăr
  nerecuperabil este quarantined și exclus din learning/calibrare;
- cât timp probabilitatea pe path nu este validată, minimum 70% din poziție
  rămâne core la targetul standard și maximum 30% poate deveni runner OCO;
- `shakeout_risk_score >= 20` și `DIRECT_CONTINUATION` la maxim local fără
  micro-retest live sunt blocaje non-compensatorii de intrare;
- o ieșire strategică pe pierdere cere minimum trei dimensiuni independente,
  dovadă live și trei profile consecutive; datele lipsă sau depth slab în
  contradicție cu fresh buying pe tape nu mai sunt semnal de vânzare;
- ranking telemetry este compactată, iar evenimentele money/execution sunt
  păstrate separat în `tekel_execution_audit.log`.

Contractele păstrate: analiză `XXXUSDT` → execuție `XXXUSDC`, exact 98% din
USDC liber după toate gate-urile, o singură poziție, target standard +1,2%,
stop de urgență −4%, floor strategic de 4 ore și orizont normal de 10 ore.
Protecția exchange-side, reconcilierea, instance/account lock și UI-ul read-only
rămân autoritare.

Înainte de live rulează `bash setup_mac.sh`, apoi
`bash start_live_mac.sh --check-only`. Nu copia `botafin_state.json` dintr-o
instanță care încă rulează și nu porni două versiuni pe același cont.

Detalii: `TEKEL_V8_23_32_COMPLETE_LOG_TRADE_ARCHITECTURE_AUDIT.md`,
`TEKEL_V8_23_32_TRADE_BY_TRADE_AUDIT.csv`,
`TEKEL_V8_23_32_LIVE_RUNBOOK.md` și
`TEKEL_V8_23_32_VALIDATION_SUMMARY.txt`.

---

# TEKEL V8.23.29 — OCO Fee-Basis & Market-Regime Hardening

Aceasta este ediția **LIVE READY**: `.env` este inclus, are trading real activ,
paper dezactivat și toate guardrail-urile sincronizate. Credentialele Binance sunt
intenționat goale, astfel încât startup-ul se blochează până le completezi local.
Detalii: `TEKEL_V8_23_29_LIVE_READY_CONFIGURATION_REPORT.md`.

V8.23.29 repară incidentul confirmat în logurile live V8.23.28: toate cele opt tranzacții persistate aveau fills exacte și comision BNB contabilizat, dar conversia istorică a comisionului în USDC era marcată `ESTIMATED_THIRD_ASSET_FEE`. Controllerul interpreta greșit acest marker drept cost basis nesigur și ieșea înainte de orice evaluare; de aceea `staged_profit_runner.last_eval_ts` a rămas zero și nu a existat niciun eveniment OCO.

Schimbări principale:

- OCO acceptă acum exclusiv fills exacte cu inventar complet al comisionului; o conversie istorică BNB/USDC verificabilă este eligibilă, cu buffer conservator configurabil. Datele mixte, lipsă, migrate, near-ticker sau fee neplauzibil rămân fail-closed.
- Ineligibilitatea cost basis nu mai este tăcută: runtime-ul persistă verdictul și profilul, le proiectează în API/UI și emite evenimentul throttled `staged_runner_cost_basis_ineligible`, cu motiv auditabil.
- Clasificarea regimului este recalibrată pentru universul real observat, iar admiterea este specifică regimului. În piață rece/distribuție se admit numai lideri relativi confirmați live; broad selloff, rotația volatilă și intrările `DIRECT_CONTINUATION` au condiții distincte.
- Revalidarea expectancy nu mai poate transforma un edge economic insuficient într-un BUY și nu mai poate ocoli freshness/peak-chase guards.
- Adaptive Hold poate închide după fereastra strategică o continuare care a avut MFE parțial, a cedat impulsul și nu mai are suport live, fără să slăbească limita de urgență sau protecția exchange-side.
- Contractele rămân neschimbate: exact 98% din USDC liber după admitere, analiză `XXXUSDT` → execuție `XXXUSDC`, un singur trade, LIMIT inițial integral la +1,2%, staged OCO și UI read-only. Auditul poziției arată separat calitatea fee-ului, eligibilitatea bazei OCO, ultima verificare și profilul regimului folosit la admiterea BUY.

Validarea release-ului include toate suitele istorice plus regresiile V8.23.29 pentru reachability OCO cu fee BNB, cost basis fail-closed, regimuri de piață, expectancy/freshness și payoff repair. Nu sunt trimise ordine live în validare.

Pentru probe, limitări și migrare: `TEKEL_V8_23_29_COMPLETE_AUDIT_REPORT.md`, `TEKEL_V8_23_29_LIVE_RUNBOOK.md` și `TEKEL_V8_23_29_VALIDATION_SUMMARY.txt`.

---

# TEKEL V8.23.26 — Equity Drawdown Recovery Hardening

V8.23.26 repairs the V8.23.25 sliding/non-expiring equity drawdown cooldown. A drawdown episode now progresses `COOLDOWN -> RECOVERY_TRADING -> NORMAL`, with re-arm only after material additional deterioration. State schema 9 migrates to 10 and legacy sliding deadlines are repaired on first load. Strategy admission, single-slot execution, 98% USDC allocation and staged protection/OCO contracts remain intact. See `TEKEL_V8_23_26_COMPLETE_AUDIT_REPORT.md` and `TEKEL_V8_23_26_LIVE_RUNBOOK.md`.

---

# TEKEL V8.23.25 — Protection Idempotency & Stream Heartbeat Hardening / Mac / Live Runtime

V8.23.25 repară incidentul observat în logurile live V8.23.24: răspunsul normal al MARKET BUY și recovery-ul BUY puteau procesa concomitent aceeași umplere, trimițând de două ori același `revsell_*`. Binance accepta primul LIMIT SELL și răspundea celui de-al doilea cu `-2010 Duplicate order sent`; runtime-ul interpreta greșit răspunsul ca dovadă că poziția nu este protejată. Protecția post-BUY, recovery-ul și monitorul folosesc acum un singur lifecycle owner reentrant, apelurile duplicate pentru aceeași identitate BUY sunt coalesced, iar un răspuns duplicate-order declanșează obligatoriu query/adopție după clientOrderId.

Monitorul reconciliază acum orice `POSITION_UNPROTECTED` cu adevărul bursei chiar dacă state-ul păstrează un `sell_order_id`. Astfel, un LIMIT deja acceptat este reatașat, iar controllerul OCO devine din nou accesibil la ciclul următor. Fluxurile publice broad-market și tape folosesc heartbeat-ul serverului Binance; timeout-ul client suplimentar 15s/10s care a produs reconectări false sub sarcină a fost eliminat. Freshness gates și blocarea fail-closed rămân active.

Strategia nu a fost recalibrată: bugetul rămâne exact 98% din USDC liber, analiza rămâne USDT cu execuție USDC, există un singur trade activ, primul SELL este LIMIT integral la +1,2%, staged OCO preevaluează de la +0,8% și decide de la +0,95% după două confirmări live.

UI-ul V8.23.24 este păstrat integral: Overview rămâne fără scroll la desktop recomandat (minimum 1366×768), iar meniul `Audit poziție` expune ordinele BUY/SELL/OCO, cantitățile protejate și reziduale, split-ul core/runner, etapele OCO, Adaptive Hold, heartbeat-ul și reconcilierea. UI validează dinamic contractele backend (98%, USDT→USDC, un trade, LIMIT +1,2%, read-only) și ridică alertă critică dacă protecția, recovery-ul, contractul sau freshness-ul sunt incompatibile.

Polling-ul este protejat cu `try/finally`: o eroare de endpoint sau randare nu mai poate opri actualizările următoare. Tabelele și drawer-ul sunt accesibile și din tastatură, iar metricile de reconciliere și confirmare nu mai dispar la breakpoint-ul desktop compact.

V8.23.23 păstrează integral strategia și execuția V8.23.22, dar înlocuiește interfața veche cu un Operational Command Center read-only. Ecranul `Overview` este încadrat într-un singur viewport desktop și prioritizează numai statusul motorului, poziția activă/OCO, contextul pieței, siguranța și ultimele cinci tranzacții. Research-ul de piață, candidații, istoricul complet și diagnosticul sunt separate în meniurile `Piață`, `Candidați`, `Tranzacții` și `Sistem`.

Polling-ul principal folosește payload-ul bounded `/api/ui/overview`—maximum trei setup-uri și cinci tranzacții—în loc să transfere la fiecare două secunde întregul audit cu până la 300 de tranzacții. `/api/state` este accesat numai pentru ecranele secundare. UI-ul nu expune acțiuni BUY/SELL/cancel și nu schimbă ordine sau parametri.

Runtime-ul folosește 98% din USDC liber după ce toate gate-urile permit BUY. Controllerul OCO etapizat rămâne neschimbat: LIMIT integral la +1,2%, preevaluare de la +0,8%, promovare numai după două confirmări live și ținte +2% / +3% / +4% (rar +5%) cu floor monoton, fee-aware. Semnalul mediu păstrează 70% core la +1,2% și alocă 30% runner; semnalul puternic poate promova întreaga poziție. Monitorizarea poziției rulează într-un worker unic separat, la intervalul `BOTAFIN_ORDER_POLL_SEC`, astfel încât un shadow scan lent nu suspendă decizia OCO.

Orice schimbare OCO este implementată explicit ca prevalidare → anulare → confirmare → recreare. Tape buyer-control și bid support/refill sunt cerințe obligatorii; datele stale, seller pressure, ask wall, exhaustion, cost basis estimat ori regim de distribuție păstrează protecția existentă. Un trailing OCO pornește din următorul trade fără `stopPrice` de activare; dacă filtrul Binance sau distanța față de limita floor nu permite trailing sigur, se folosește stop fix.

Validarea release-ului nu mai poate raporta PASS dacă Flask, requests, websocket-client sau oricare versiune exactă din `requirements.lock` lipsește/diferă.

**Important:** un holding material găsit în cont fără dovadă de ownership TEKEL NU este adoptat/vândut automat. `BOTAFIN_LIVE_POSITION_RECOVERY_ALLOW_UNOWNED_BALANCE_ADOPTION=0` este implicit. Inclusiv un sold BNB material poate cere reconciliere manuală; nu există excepție tăcută pentru BNB deoarece BNB poate fi și activ tranzacționabil.

# TEKEL V8.23.17 — Execution Recovery & Calibration Hardening

TEKEL rulează pe Binance Spot. Analiza se face pe `XXXUSDT`, iar execuția numai pe perechea corespondentă `XXXUSDC`. Sunt eligibile numai active cu ambele perechi active. Se păstrează un singur trade live activ.

## Capital

După ce un candidat trece toate gate-urile, sizing-ul live este determinist:

```text
spend_usdc = floor(free_usdc × 0.98, 0.01 USDC)
```

Path, expectancy, quality sau risk score nu reduc procentul de alocare. Filtrele decid **dacă** intrăm; Binance filters și soldul liber decid dacă ordinul este tehnic executabil.

## Live

Arhiva este configurată pentru live, dar nu conține credențiale. Introdu local numai cheile tale în `.env` și nu le trimite în chat.

```env
BINANCE_TRADING_ENABLED=1
BOTAFIN_PAPER_TRADING_ENABLED=0
BOTAFIN_LIVE_CONFIRMATION=I_UNDERSTAND_REAL_BINANCE_ORDERS
BOTAFIN_BINANCE_ACCOUNT_LOCK_ID=main_spot_account
```

Pornire pe Mac:

```bash
bash setup_mac.sh
bash start_live_mac.sh --check-only
bash start_live_mac.sh
```

## Ce schimbă V8.23.17

### 1. Heuristic expectancy WATCH nu mai este un veto absolut înainte de calibrare

Un `net_expectancy_profile.action=watch` poate fi revalidat numai dacă:

- path-ul canonic este `ALLOW`;
- calibration sample count este insuficient / euristic;
- edge-ul nu este sub floor-ul de siguranță;
- probabilitatea euristică depășește floor-ul;
- tape-ul curent este puternic și suficient ca notional;
- depth-ul curent este sănătos;
- nu există seller pressure / depth fading;
- există reawakening sau micro-retest;
- există microbook support / bid refill / retest.

Dacă expectancy este calibrat cu suficiente mostre și rămâne `WATCH`, rămâne hard veto.

### 2. Volume Intelligence contextual

Volumul istoric USDC slab nu mai poate elimina automat un setup bun înainte de a permite tape/depth curent să îl confirme. Există trei stări:

- `allow` — historical participation suficient;
- `require_live_confirmation` — participare istorică slabă, dar ordinul este mic față de piață; cere microstructură live mult mai puternică;
- `block` — ordinul este material față de volumele recente sau avem volume/price rejection real.

Nu este bypass: `require_live_confirmation` adaugă o cerință, nu o elimină.

### 3. Entry-drawdown / second-push revalidation

Doar motivele tranzitorii (ex. lipsă second push/reawakening) pot aștepta o confirmare live nouă. Peak-chase sever, near-target peak, fake-bounce, stale opportunity sau pullback mare rămân hard WATCH.

### 4. Blocked Counterfactual Outcomes

Fiecare opportunity cycle blocat de un gate important primește, când există preț local valid:

- bid/ask/last la momentul blocării;
- calitatea prețului (`PARTIAL_DEPTH_EXECUTABLE`, `STREAM_BID_ASK`, proxy fallback);
- gate + profilul care a luat decizia;
- path și expectancy;
- MFE / MAE;
- target +1.2% / invalidation;
- time-to-target și horizon result.

Acest tracker este strict research-only și are `live_calibration_eligible=false`; nu poate trimite ordine și nu schimbă automat parametrii live.

## Post-BUY

V8.23.15 Adaptive Hold rămâne activ. Targetul principal este +1.2%; lipsa de follow-through rapid nu mai produce singură SELL. Emergency stop-ul rămâne separat și imediat. Recovery/extended hold pot ajunge până la 25h numai când structura și piața justifică.

## Guardrails care NU au fost relaxate

- single active trade;
- exchange filters / min-max notional / MARKET_LOT_SIZE;
- data quality fail-closed;
- final live instant execution confirmation;
- stale/peak/fake-bounce hard protections;
- calibrated expectancy WATCH;
- emergency position stop;
- daily/global/equity risk guards;
- User Data Stream required;
- persistence fail-closed;
- account/process locks;
- OCO/protection/reconciliation ownership.

## Research files noi

```text
logs/research/tekel_blocked_counterfactual_state.json
logs/research/tekel_blocked_counterfactual.jsonl
```

Acestea trebuie incluse în orice arhivă de loguri trimisă pentru audit.
