# TEKEL 43.8 — proiect complet, corecții ale streamurilor și admisiei

Versiune: `TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS`.
Data livrării: 24 noiembrie 2026. Bază: ultima distribuție 43.7,
SHA-256 `a1ab926652b45b3f18e5dca1f8fcb3200e2f514123145af971a5fbb452350ab0`.

## Ce s-a reparat

1. **Conexiuni vii fără progres.** Un watchdog urmărește separat mesajele valide
   broad-market și transportul PING/PONG pe ceas monotonic. Cere reconectarea,
   invalidează disponibilitatea generației vechi și limitează retry-urile. O
   conexiune tape liniștită cu heartbeat nu este confundată cu o conexiune moartă.
   Închiderea lentă a socketului nu trebuie să blocheze watchdogul.
2. **Istoric de preț trunchiat de densitate.** Pe lângă ultimele puncte brute,
   retenția păstrează ancore și extreme în bucketuri temporale cu memorie limitată.
   Un randament de 60 s nu este publicat ca atare dacă există numai 36 s de date.
   Fiecare fereastră expune ancora, durata efectivă și acoperirea.
3. **Date incomplete interpretate drept zero.** Înaintea inferenței de intrare,
   contractul temporal nativ v2 cere acoperire completă pentru 3/10/30/60 s.
   `None` nu poate deveni un trend neutru care acordă BUY. Guardurile existente
   pentru surse, prospețime și risc rămân obligatorii.
4. **Enum delayed inconsistent.** Producătorul și consumatorul folosesc aceeași
   clasificare; denumirea legacy este normalizată explicit. Aceasta nu anulează
   confirmările lifecycle, expectancy, date sau execuție.
5. **Fezabilitatea economică vizibilă.** Backendul, logul de startup și UI-ul
   explică dacă modelul poate atinge pragurile configurate. Calculul folosește
   aceeași formulă și aceleași cerințe ca admisia reală. Este diagnostic, fără
   autoritate BUY; probabilitatea euristică nu devine probabilitate validată.
6. **Trasabilitate până la pre-submit.** Se păstrează decision/opportunity IDs,
   originea funnelului și timpii separați de scanare, selecție și reevaluare.
   Snapshoturile shadow includ acoperirea temporală. Dovezile de klines păstrează
   identitatea barelor USDT/USDC și faza provisională, fără a înlocui valorile
   intrabar cu închideri viitoare.
7. **Actualizare și rollback.** Manifestul, UI-ul și uneltele identifică 43.8;
   instalatorul vizează implicit directorul 43.7 și păstrează configurația,
   runtime-ul și preferințele locale. Refuză linkuri externe în distribuție și
   credențiale completate în fișierele env distribuite. Instalarea afișează și
   comanda exactă de rollback.

## Configurația financiară păstrată

- Binance Spot; USDT pentru analiză, USDC pentru execuție, perechi active în ambele
  cotații și confirmare executabilă USDC.
- LIMIT SELL inițial la +1,5% brut; ordinele OCO noi sunt dezactivate.
- Stop software −2%, cu vârstă minimă 30 s; hold normal 10 h, absolut 12 h.
- Risc per trade 1,25%; pierdere zilnică 2,5%; drawdown guard 8%.
- Cap cash 98%, dar sizing-ul de risc poate aloca mai puțin: aproximativ 50% la
  profilul curent și buget zilnic neconsumat. O singură poziție de strategie.
- Pragurile de fee, lichiditate, edge și confirmare nu au fost relaxate.
- Schema state rămâne 12; configurația și istoricul existente nu se resetează.

## Intrări posibile și limite

La parametrii actuali, modelul euristic are un plafon optimist de edge de aproximativ
0,070% la spread zero. Unele regimuri cer mai mult. Aceste contexte rămân refuzate,
acum explicit în UI, nu sunt transformate în BUY printr-un bypass.

Un candidat eligibil trebuie să poată parcurge traseul până la MARKET BUY și
protecția LIMIT SELL; acest traseu este verificat cu furnizori exchange simulați.
Acoperirea temporală incompletă, triggerul expirat și limitele de risc trebuie să
oprească ordinul. Raportul de validare al exactei arhive este livrat separat de ZIP.
Testele nu reprezintă ordine sau fill-uri reale și nu certifică profitabilitatea.

Acest release nu promite o tranzacție indiferent de piață, profit zilnic sau
atingerea capitalului țintă. Nu promovează rezultatele SHADOW_PROXY în calibrări
LIVE. Politica numerică a agregatelor tape/depth rămâne cea precedentă, cu metadate
suplimentare de acoperire; nu este declarat validat un replay complet de book/fills.

## Instalare în copia existentă

Dezarhivează în `/Users/ciunguletantonio/Downloads/tekel43_8_work`, oprește procesul
vechi și rulează:

```bash
cd /Users/ciunguletantonio/Downloads/tekel43_8_work
bash install_update_mac.sh /Users/ciunguletantonio/Downloads/tekel43_7_work --check-only
bash install_update_mac.sh /Users/ciunguletantonio/Downloads/tekel43_7_work
bash /Users/ciunguletantonio/Downloads/tekel43_7_work/start_live_mac.sh --check-only
bash /Users/ciunguletantonio/Downloads/tekel43_7_work/start_live_mac.sh
```

Directorul activ păstrează numele 43.7, iar aplicația din el devine 43.8. Dacă
directorul activ este altul, folosește calea lui explicită. `.env`, `logs/**`,
state-ul, istoricul, `.venv` și `.vscode` sunt protejate. Nu se oprește automat
procesul și nu se șterge lockul după vechime.

Instalatorul afișează `backup`, `start_command` și `rollback_command`. Pentru
revenire, oprește procesul și execută exact `rollback_command` primit. Nu înlocui
state-ul cu unul gol și nu porni în paralel o copie separată a aceluiași cont.

## Competențe efectiv consultate

Master Project Orchestrator a coordonat trei roluri: stream/time, contracte de
admitere și review independent QA/release. Implementarea a folosit:

- Master Project Orchestrator;
- Senior Python Engineering;
- Production Reliability & Incident Engineer;
- Temporal Signal Intelligence;
- Repository Forensics & Code Auditor;
- Formal Verification & Trading Invariants Engineer;
- Observability & Logging Engineer;
- UI, API & Product Engineering Specialist;
- Independent Technical & Trading Red-Team Auditor;
- QA & Regression Testing Engineer;
- Release & Version Management Engineer.

Pentru fiecare au fost citite SKILL.md, contractul și protocolul. Auditul 43.7
anterior rămâne sursa diagnosticului; nu este prezentat ca o validare financiară a
noii versiuni. Fișierele și funcțiile anterioare sunt păstrate, cu excepția
înlocuirilor controlate descrise aici și în manifestul diferențelor.
