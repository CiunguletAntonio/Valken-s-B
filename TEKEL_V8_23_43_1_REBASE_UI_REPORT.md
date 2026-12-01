# TEKEL V8.23.43.1 — reluare din V43 și remedierea UI

## Decizia și proveniența

Baza solicitată explicit de utilizator este arhiva V43, SHA256 `e197552572e47b1cf2e96903651fc909cfc067d6dcf9aca886cef80166a93218`. Această decizie înlocuiește V51 ca bază de dezvoltare. V43.1 este o ramură nouă, într-un folder separat; nu s-a instalat peste procesul LIVE, nu s-au trimis ordine și nu s-a restaurat starea istorică în cont. Toate cele 100 de fișiere V43 sunt păstrate. Documentele istorice sunt probe, nu instrucțiuni noi.

Codul `app.py` din arhivă are SHA256 `78ba4f18b82ec75e9a87d96cb39381f29544d39e31ed98124984628d1a0d8e3d`, identic cu baza V43 analizată în investigația anterioară. Jurnalul atașat are SHA256 `9a4c306dbcf441e68e511196d23b1a888851d118cf1ce31a53909db6aea683dc`, identic cu jurnalul V43 verificat anterior. Nu am confundat cei 31 de trade-uri închise din această arhivă cu cohorta de 32 din folderul local mai recent; închiderea ulterioară PEPE nu este în arhiva atașată.

## Eroarea UI: cauză demonstrată

Captura afișează două alerte: prag +1,2% și fallback +1,2…1,5% neconfirmate. În V49–V51, backend-ul folosește +1,5% și +1,5…1,8%, iar `templates/index.html::validateContracts()` încă verifica literal valorile vechi. Reproducerea cu HTML-ul și API-urile reale V51, capturate în runtime de test, a produs exact cele două mesaje. Backend-ul avea `state_recovery_required=false`, dar `systemState()` numea orice incompatibilitate „Recovery”. Acesta este un defect de afișare/compatibilitate, nu o dovadă de recuperare a inventarului la bursă.

Defectul era prezent și în V51 livrată anterior. Atunci verificarea Python a trecut, iar harness-ul JavaScript nu a fost executat. În această etapă am folosit motorul Node accesibil prin unealta JavaScript, deși executabilul Node nu este în PATH-ul terminalului.

Apariția exactă a aceleiași cauze în V44 NU este demonstrată: fișierele V44 inspectate au trigger +1,2% și fallback +1,2…1,5%, în acord cu verificările UI de atunci. Nu există loguri ale momentului capturii în arhiva V43. Pot exista alte cauze pentru simptomele observate inițial în V44; nu le atribuim automat acestui defect.

Corecție: backend-ul construiește un singur snapshot de contract, folosit atât la randarea HTML cât și în `/api/ui/overview`. JavaScript compară răspunsul cu politica acestei randări, păstrând validarea tipurilor numerice, schemei, versiunii, read-only și simbolurilor USDT/USDC. Valorile lipsă, null, string sau NaN nu sunt acceptate. Nepotrivirile reale rămân alerte și se numesc „UI incompatibilă”; o problemă reală a poziției/persistenței continuă să fie „Recovery”. Nu s-au ascuns alertele și nu s-au relaxat filtre de trading.

Harness-ul vechi folosea un fixture V29 și nu cerea explicit zero erori de contract la pornire. Acum consumă HTML și JSON generate de Flask-ul real. Are 13 scenarii, rulate cu politica V43 și separat cu geometria +1,5%/+1,5…1,8%, exclusiv ca regresie UI. A doua geometrie NU este activată în strategie.

## Politica activă și schimbările limitate

- Intrări, scoruri, revalidare tape/depth/USDC, lifecycle și logică structurală: V43.
- Alocare: 98% din USDC eligibil, buffer/filtre Binance și un slot; fără sold presupus.
- LIMIT inițial +2%; decizie +1,2%; fallback +1,2…1,5%; protecția de profit și ownerii de reconciliere V43 păstrați.
- Stop de urgență software: −4%, cu limitările de gap, slippage și conectivitate. V43 nu instala bracket-ul negativ de −4% imediat după BUY introdus ulterior în V44; revenirea nu îl preia automat. Acesta este un risc funcțional important, nu o garanție de pierdere maximă exactă.
- Limita cerută anterior de utilizator, 10–12h, rămâne valabilă: evaluare normală la 10h și cap absolut 43.200 secunde. Extensiile V43 de 16/25h sunt limitate la 12h. Acesta este control de politică, nu calibrare demonstrată ca mai profitabilă.
- Capul este independent de o recomandare strategică veche și de runner/atingerea anterioară a țintei. Solicită ieșirea prin owner-ul SELL existent, care verifică/cancelează/reconciliază înaintea mutației; nu introduce un SELL paralel. Timpul original al intrării este păstrat la restart. Dacă lipsește, se loghează explicit și nu se inventează o expirare.
- Mecanismele de admitere sunt cele V43. Modulele V44+ pentru tier/model authority, porțile suplimentare de bandă/BTC și aprobarea de model V50 nu fac parte din această bază. Nu am dezactivat selectiv filtre V43 ca să produc BUY-uri.
- PAPER și cercetarea V43 rămân neschimbate. Cercetarea păstrează orizontul istoric de 25h și este PROXY, nu calibrare a execuției LIVE la 12h. PAPER nu este certificat ca echivalent cu runner-ul LIVE. Nu există validare financiară nouă sau auto-promovare a unui model în această livrare.

## Arhitectura și impactul inspectat

Inițializare/config/TLS/lock → WS și date REST → univers USDT/USDC și scanare → clasificare/lifecycle/filtre → confirmare live și selecție → wallet/sizing fix și validare exchange → BUY/incertitudine/reconciliere → LIMIT/profit runner/OCO și monitorizare → SELL/contabilitate → jurnal/state → UI/API.

API-ul și HTML-ul folosesc acum `_ui_contract_snapshot()`. Schimbarea este de reprezentare; componentele UI sunt read-only. Schema stării LIVE rămâne 12. Controlul duratei afectează motorul pur de hold și owner-ul de timeout; dimensiunea, client IDs, ledger-ul, cancel/recovery și fill ownership nu sunt rescrise. Douăsprezece module esențiale au hash identic cu V43: inventarul este în `audit_rebase43/preserved_modules.json`.

Auditul actual este concentrat pe configurare, UI/API, hold și limitele revenirii. Inventarul static de 79 module Python identifică importuri și funcții; citirea pentru AST nu este declarată inspecție semantică integrală a fiecărei funcții. Nu declar audit financiar complet sau revizuire completă a componentelor neinspectate acum. Concluziile analizei anterioare V43 sunt reutilizabile numai pentru sursele identice, nu ca validare a unui cont actual.

## Logurile și simbolurile disponibile

Arhiva logurilor are SHA256 `642211b8fd2f0205fd57ee107175eaa79874988afcc6db11752304c60ca98600`. Au fost inventariați membrii și parcurse 235.830 linii din toate cele 25 de fișiere principale: 20.10.2026 15:12:50,563–22.10.2026 18:23:40,047. Jurnalul de trade-uri acoperă cumpărări începând cu 06.10 și închideri până la 22.10 13:02. Snapshot-ul de la 22.10 18:23 arată PEPEUSDC SELLING, ordin LIMIT. Acesta este istoric, nu poziție actuală verificată.

În fișierele principale există două evenimente `emergency_position_loss_exit_triggered`, un `global_risk_guard_armed`, un `adaptive_post_loss_recovery_armed` și un `trade_start_blocked_required_execution_stream_unhealthy`. Acestea sunt evenimente explicabile ale controlului de risc/date, nu dovada că UI a oprit execuția. Mai ales ultimul nu justifică bypass-ul cerinței de stream sănătos.

`audit_rebase43/TRADES_43_ATTACHED_31.json` inventariază fiecare închidere atașată, timpii/identitățile și câmpurile financiare raportate; `SYMBOLS_WITH_CLOSED_TRADES.json` le grupează. Sunt rezumate istorice, fără reconcilierea originală a tuturor fill-urilor/fee-urilor; PnL nu este publicat ca verificat. Lista nu pretinde că include fiecare candidat fără BUY din toate perioadele lipsă.

LINKUSDC apare în captură ca setup ready, scor 20. Aceasta nu dovedește că toate porțile de BUY au trecut sau că a fost trimis un ordin. Arhiva V43 se termină la 22.10 și nu poate reconstrui decizia de la 31.10 20:51 din captură. Nu am obținut în această etapă o sursă independentă de piață în timp real și nu am calibrat strategia pe baza unei cotații presupuse.

## Testare și limite

Vezi `TEKEL_V8_23_43_1_VALIDATION_SUMMARY.json` și raportul extern de verificare a arhivei. Testele au rețea blocată, credentiale goale și runtime separat. Harness-ul JavaScript execută codul de producție cu DOM simulat și payload-uri Flask reale; nu este test vizual Chrome sau probă de execuție Binance.

Runner-ul adăugat descoperă și fișierele fără `main`; validatorul V43 executa direct o listă incompletă de module. Singura adaptare a probei sintetice de configurare elimină markerul de test din procesul care verifică un profil de producție fictiv; protecția de rețea rămâne activă.

Nu sunt executate: verificări de ordine/sold pe cont, tranzacții LIVE, backtest net validat pentru 12h sau certificare a targetului 3–6%/zi. Poarta integrală de release rămâne condiționată de lock-ul dependențelor și type checking în mediul țintă. Revenirea la V43 nu dovedește profitabilitate și nu remediază automat riscurile de contabilitate/execuție constatate în auditul anterior; acele corecții ulterioare nu au fost preluate mascat în această ramură.

## Migrare și următoarea evoluție

Extrage în folder nou. Păstrează versiunea instalată și runtime-ul actual; nu restaura `botafin_state.json` din arhiva veche PEPE. Completează numai local cheile în `.env` V43.1 și identitatea contului. Nu copia integral vechiul `.env` peste configurația nouă. Nu porni două procese pentru același cont. Dacă există ordine curente, oprirea/migrarea și pornirea versiunii mai vechi cer reconcilierea identităților și a inventarului curent; compatibilitatea cu ordine create de V44+ nu a fost certificată prin acces la cont.

Următoarea etapă de evoluție are baseline V43.1: (1) rulare observabilă și reconciliere efectivă, (2) corecții izolate de contabilitate/protecție cu regresii, (3) comparație cronologică pe aceleași oportunități și costuri, inclusiv excluderi și capital ocupat. Calibrarea unui filtru cere avantaj net OOT și drawdown fără degradare, cu trial-uri păstrate și intervale de incertitudine pe zile; fără criterii alese din ultimele pierderi. Nicio promisiune de profit garantat.

Skilluri aplicate efectiv: Master Project Orchestrator, Repository Forensics & Code Auditor, UI, API & Product Engineering Specialist, Senior Python Engineering, QA & Regression Testing Engineer și Release & Version Management Engineer. Registrul conține documentele consultate în conversație și hash-urile lor. Fără subagenți.
