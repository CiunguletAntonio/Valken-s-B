# TEKEL V8.23.43.2 — diagnostic V43.1 și decizia de evoluție

Data analizei: 02.11.2026. Bază: ultima livrare V43.1, nu V49/V51. Autor: un singur agent; nu s-a făcut review independent prin delegare. Documentele istorice incluse în proiect sunt referințe, nu instrucțiuni de activare.

## Decizia integrată

**Lipsa BUY este reală. În fereastra analizată nu există o observație în care toate porțile să permită intrarea. Am corectat separat o nepotrivire reală de cadență: verificarea LIVE a setup-urilor existente depindea de scanarea de circa 15 secunde, deși folosește ferestre micro de 3/10 secunde.** Nu este demonstrat că această nepotrivire a ratat un anumit număr de tranzacții profitabile.

V43.2 reevaluează setup-urile LIVE între scanări, implicit la o secundă, când există un nou input de stream sau un nou context de scanare. Rulează același pipeline de admitere și aceeași validare finală înainte de BUY. Nu adaugă o excepție pentru ETH, nu relaxează filtre și nu forțează intrări pentru a atinge un target zilnic. Corecția tehnică are teste; avantajul financiar rămâne **NEEDS_VALIDATION**.

**Extensia la întreaga arhivă V43.1 confirmă diagnosticul:** jurnalul principal acoperă 31.10.2026 23:02:16.334 – 02.11.2026 07:53:02.971, cu 88.590 înregistrări structurate și zero înregistrări timestampate neparsate. Sunt 26.713 matrice, 49 simboluri la admitere, 43 canonical ALLOW, 3 market-regime ALLOW și zero matrice cu toate porțile ALLOW; nu apare niciun finalist ales. Gate-ul de regim nu este permanent închis: în cele trei observații care îl trec, alte condiții împiedică BUY.

Funnel-ul întregii arhive: 31.10 23:02:18.205 – 02.11 07:53:17.083; 7.880 cicluri, 244 simboluri, zero cicluri cu reconstrucție incompletă a stării funnel, 52 simboluri emise. Jurnalul prioritar integral are 2.754 înregistrări, fără erori de parsare și fără evenimente de BUY/fill/închidere noi. Tabelele `FULL_SYMBOLS_244.csv` și `FULL_PER_SYMBOL.md` acoperă perioada integrală; datele `FULL_*` păstrează mostrele și locatorii. Reconstituirea stării funnel nu înlocuiește capturarea fiecărui tick/orderbook.

Decizii explicite:

1. Păstrăm V43.1 ca baseline și corectăm cadența evaluării, nu frecvența descărcării întregii piețe.
2. Scanarea rămâne proprietarul rotației abonamentelor. Evaluatorul rapid nu mută watchlist-urile și nu resetează încălzirea tape/depth.
3. Un singur proprietar controlează selecția și pornirea ordinului, indiferent dacă apelul vine din scanare sau din evaluator. Pozițiile și ordinele incerte blochează alt BUY.
4. Păstrăm maturitatea, retestul, filtrele de volum, cost, lichiditate, regim, calitate a datelor și toate controalele de risc. Nu micșorăm pragurile ca să explicăm retrospectiv ETH.
5. Păstrăm politica solicitată: 98% din USDC liber, un singur slot, stop software configurat −4%, limită absolută LIVE 12 ore. Acestea nu sunt promisiuni de pierdere maximă realizată sau de profit.
6. Nu activăm modelul de expectancy fără validare și nu transplantăm porțile V44–V51. Nu există în această livrare dovadă că strategia poate produce 3–6% net pe zi.

## Proveniență, acoperire și inventar

Cod baseline: `TEKEL_V8_23_43_1_BASELINE_UI_CONTRACT_FIX`; `app.py` SHA256 `9aa10763598efa187dd9f6eedbeb637b8775b4ee2f72a9c72306c942cb39c066`. Arhiva ultimei livrări V43.1: SHA256 `fd5990bc1589e9bbd31a848e358877f6fca16c6e42c1649f7c62e3e39da448c6`. Codul instalat V43.1 a fost comparat cu acest baseline; configurația personală a fost citită în formă sanitizată, fără copierea cheilor. Starea furnizată declară aceeași versiune în `runtime_provenance`, status IDLE și istoric gol. Nu există un hash de cod atașat fiecărei decizii istorice; nu pretind verificarea binarului la fiecare timestamp.

Intrarea principală: `/Users/ciunguletantonio/Downloads/tekel43_1_work/logs_tekel43_1_work.zip`, SHA256 `cabb15e9ae0301e8728cf7677d4ad6ab5c815f8ebc6cdaf4672fdf3db91d8078`. Inventarul central are 52 intrări, dintre care 24 fișiere utile; restul sunt directoare/metadate macOS. Nicio metadată macOS nu este considerată log de trading.

Fereastra de diagnostic păstrează baza temporală deja analizată: **01.11.2026 19:54:07.110 – 02.11.2026 07:54:07.110, Europe/Bucharest (UTC+2)**. Jurnalul principal V43.1 se termină la 07:53:02.971, cu 64,139 secunde înainte de capăt; unele jurnale auxiliare au propriul capăt. Nu completez intervalele lipsă prin presupuneri. Perioada mai veche este inclusă în extensia integrală descrisă mai sus. Detalierea ETH rămâne în subfereastra de 12 ore și nu este extrapolată la toate momentele arhivei.

Mediu observat: LIVE activ, PAPER dezactivat, port 5051. Preflight-ul din 02.11 la 04:53:26.451 raporta `can_trade=true`, USDC liber 20,26176716 și buget aproximativ 19,85. Acesta este un snapshot istoric; nu este o verificare a contului curent. Configurația distribuită rămâne LIVE/PAPER=1/0, cu credențiale goale. Nu s-a instalat și nu s-a pornit V43.2 pe cont.

Politici suplimentare citite din configurația V43.1 instalată: daily realized-loss threshold `−0,0250`, daily/global stop după 3 pierderi consecutive, cooldown de 7.200s după 2 pierderi, equity drawdown `−0,08`, dynamic position sizing dezactivat, canary caps pentru număr/notional = 0. Aceste valori sunt păstrate. Daily risk acumulează procentele rezultatelor închise; pragul nu este un ordin care garantează oprirea pierderii portofelului exact la −2,5%, iar un singur trade poate depăși acest prag înainte de închidere. Stopul software și pragul equity nu elimină slippage-ul, gap-ul sau indisponibilitatea API.

Acoperire efectivă:

- 35.038 înregistrări din jurnalul principal, 2.875 cicluri funnel reconstruite, 244 simboluri, 45 simboluri emise ca rezultate ale scannerului și 40 ajunse în matricea de admitere.
- Jurnalul prioritar, reparsat separat după prefixul textual de timp: 1.066 înregistrări în fereastră, 0 linii neparsate. Evenimentele duplicate între principal/prioritar nu sunt adunate ca observații independente.
- Citire detaliată a traseului de admitere, actualizării contextului, monitorizării, inițializării/opririi și sănătății API; inspecție țintită a contractelor stream și a regulii regim/retest. 83 fișiere Python compilate, toate modulele de teste executate; acestea nu înseamnă lectură integrală a fiecărei linii.
- Inventarul separat indică pentru fiecare fișier: citire țintită, test executat sau doar inventariere/hash. Cache-ul exchange, toate modelele posibile și toate componentele neatinse nu primesc calificativul „audit complet”. ML validat nu este demonstrat de aceste loguri.

Datele și locatorii sunt livrați în pachetul de audit: `INPUT_LOG_ARCHIVE_INVENTORY.json`, `CODE_INSPECTION_INVENTORY.json`, `SYMBOLS_244.csv`, `PER_SYMBOL.md`, `evidence/per_symbol_funnel_43_1.json`, `evidence/per_symbol_gates_43_1.json`, `evidence/events_43_1.jsonl.gz`.

## Probleme prioritizate și statutul dovezilor

| Prioritate | Constatare și dovadă | Statut / decizie |
|---|---|---|
| P1 | În V43.1, unicul apel normal `maybe_start_trade()` este după scanare (`app.py:27896`); `SCAN_EVERY_SEC=15` (`app.py:570`). Monitorul separat `active_trade_monitor_loop()` (`app.py:26189`) deservește poziția existentă, nu setup-urile idle. Triggerul folosește 3/10/30/60s și date proaspete. | Nepotrivire arhitecturală confirmată. Corectată în V43.2. Numărul istoric de BUY profitabile ratate rămâne necunoscut. |
| P1 | 11.570 matrice; numai 10 cu canonical ALLOW; market-regime BLOCK în toate cele 11.570; zero matrice cu toate porțile ALLOW. | Blocajul observat este conjuncția filtrelor și a datelor, nu o eroare UI care ar ascunde ordine. Nu eliminăm gate-ul de regim: de regulă mai existau și alte veto-uri. |
| P1 | Lipsesc frecvent tape/depth per simbol sau sunt vechi. Bugete 40 tape / 16 depth; observații de context 38–44 simboluri. Toate cele 244 au fost selectate cel puțin o dată pentru deep scan, dar multe cicluri sunt DEFERRED. | Acoperire focalizată confirmată; nu rezultă o pană globală de 12h. Nu este demonstrat cât provine din abonamente, cât din lipsa reală a tranzacțiilor și cât din warmup. Păstrăm veto-ul pe date lipsă. |
| P1 | Stopul −4% este software; protecția inițială a bazei V43 este LIMIT SELL +2%. OCO de profit se decide ulterior la +1,2%. | Risc operațional păstrat explicit, nu prezentat ca hard stop garantat pe exchange. Schimbarea bracket-ului negativ ar modifica politica de execuție și necesită proiectare/testare distinctă. |
| P2 | `market_context_coverage_divergence`, de exemplu `logs/botafin.log.3.gz:8093`, 01.11 19:55:07.787: 244 perechi, 38 observații în ciclu, 39 rolling; regim live MIXED_ROTATION, legacy COLD_SELECTIVE. | Corecția rolling existentă trebuie păstrată. Breadth-ul se referă la eșantionul observabil, nu la toate cele 244 de monede; reprezentativitatea acestuia rămâne de validat. |
| P2 | Semnale ajunse tarde/tired, maturity watch, drawdown watch și rebase: motivele diferă per simbol și moment. | Nu toate sunt oportunități pierdute. Studiul contribuției filtrelor cere traiectorii executabile ulterioare și aceleași constrângeri de capital. |
| P2 | Dependențe instalate diferite de lock pentru cinci pachete. | Gate integral de release FAIL în acest mediu. Testele funcționale pot trece cu bibliotecile reale instalate; nu certifică reproducibilitatea mediului fixat. |

Întreruperea de stream de la 04:53 este scurtă: broad WS disconnect 04:53:05.905, reconnect 04:53:12.746, depth 04:53:12.866, veto sănătate la 04:53:12.338 și preflight reușit la 04:53:26.451. Excluderea pe durata incidentului este corectă. Acesta nu explică singur cele 12 ore fără BUY.

## Fluxul real și interdependențele

`config/env → locks și state load → exchange/time sync și streams → startup reconciliation / preflight → univers dual USDT/USDC → ticker și filtre ieftine → buget REST rotativ → daily/lichiditate/volum/structură → ROWS și ALERT_LOG/maturitate → selecție canonică → lifecycle/path/expectancy/regim/calitate live/recovery/playbook → risc/capital → revalidare finală pe USDC → intent BUY persistent → ordin și reconciliere fill → protecție inițială → monitor poziție/OCO/Adaptive Hold/ieșire → accounting și close-effects outbox → state/jurnale/UI read-only`.

Funcționează în probele disponibile: rotația universului, emiterea rezultatelor, explicațiile primului veto, tratarea datelor insuficiente, preflight-ul după reconectare și UI/API din testele reale Flask. Regimul rolling corectează denominatorul legacy. Existența acestor mecanisme nu dovedește profitabilitatea strategiei.

Fragil: evaluarea idle legată de scanner, datele micro focalizate, regim derivat dintr-un subset și multe tranziții cu stare comună în `app.py`. Incomplet pentru o demonstrație financiară: replay continuu tick/orderbook, bid/ask istoric sincronizat pe ambele parități, comisioane reale reconciliate și experiment out-of-sample. În această fereastră nu există execuție nouă prin care să verificăm întregul traseu financiar.

V43.2 schimbă numai planificarea și telemetria. `ENTRY_CONTEXT` este publicat numai după o actualizare completă sub lock; nu se restaurează ca autoritate din META istoric. Se refuză contextul lipsă, vechi, din viitor sau pus pe pauză. Monotonic time controlează backoff-ul după erori. Dacă datele equity sunt nesănătoase, recuperarea prin cereri semnate rămâne la cadența scanării; evaluatorul rapid nu o accelerează. Scanarea rămâne fallback-ul și proprietarul abonamentelor. Monitorul de poziție rămâne separat. Oprirea verifică și noul worker înainte de a raporta shutdown complet.

`maybe_start_trade()` rămâne punctul public; corpul anterior este mutat controlat în `_maybe_start_trade_owned()`, cu mutex în jurul selecției și fluxului BUY. Nu a fost eliminată nicio funcție existentă. Se adaugă un argument intern pentru a nu rearanja abonamentele la fiecare reevaluare. Configurația primește numai două opțiuni: `BOTAFIN_ENTRY_REEVALUATION_ENABLED=1`, `BOTAFIN_ENTRY_REEVALUATION_SEC=1`. Toate valorile existente în `.env` și `.env.example` sunt păstrate.

Corpurile AST pentru clasificatorul instant, admiterea canonică/regim, risk guard, plasarea LIVE/PAPER, monitorizarea poziției, timeout și contabilizarea închiderii sunt identice cu baseline-ul. Vezi manifestul de schimbări; această egalitate nu echivalează cu validarea financiară a funcțiilor respective.

## Per simbol și per trade

`SYMBOLS_244.csv` include fiecare simbol din univers, prima/ultima observație, emiterile, excluderile/defer-urile, evaluările și motivele. `PER_SYMBOL.md` include cele 45 de simboluri emise. Pentru fiecare dintre cele 40 ajunse la admitere, JSON-ul păstrează numărătorile pe gate și mostre cu ora, fișierul, linia, motivele și valorile/pragurile disponibile. În subfereastra de 12 ore, cele cinci emise care nu au ajuns la admitere sunt TRX, USD1, XPL, RSR și RUNE. Pe întreaga arhivă, numai USD1, OP și U dintre cele 52 emise nu apar în matricea de admitere; celelalte simboluri au putut ajunge la admitere înainte de subfereastră. Nu le etichetăm ca BUY respins de un gate care nu a fost evaluat.

Cele 539 de chei de deschidere counterfactuală au următorul prim veto: advanced/maturity 262, canonical 121, entry drawdown 87, stale rebase 26, live drawdown revalidation 21, live volume 19, market regime 2 și data-quality pre-inference 1. Sunt chei de cercetare dependente temporal, nu 539 tranzacții independente. Cele 11.570 matrice shadow pot evalua filtre din aval după primul veto; nu reprezintă execuții ale întregii ramuri LIVE.

Nu există BUY/SELL nou identificat în jurnalul principal și în cel prioritar în fereastră; starea V43.1 este IDLE, fără istoric de trade nou. Prin urmare, detectare→confirmare→decizie este analizabilă parțial, dar ordin→fill→ieșire→inventar/fee/PnL net **nu există pentru o tranzacție nouă în acest eșantion**. Nu publicăm PnL verificat, win rate sau profit factor pe simulările counterfactuale. Tranzacțiile istorice din alte rulări nu sunt amestecate aici.

### Trei momente din întreaga arhivă când regimul permitea intrarea

- NEARUSDC, 01.11 00:03:21.900, `logs/botafin.log.7.gz:2315`: canonical și regim ALLOW, edge estimat 0,2433%; primul/unicul veto shadow este `waiting_for_maturity_confirmation`, cu `buy_allowed_by_maturity=false`, fake-bounce low și pereche confirmed. Nu este o ocazie ratată exclusiv din cauza regimului.
- NEARUSDC, 01.11 12:28:07.014, `logs/botafin.log.4.gz:4757`: canonical și regim ALLOW, edge estimat 0,2924%; unicul veto este instant execution, `WAIT_RETEST` / `slow_retest_not_confirmed_by_current_microstructure`. Existența buyer dominance și suportului de book nu compensează condiția explicită de retest. Cadența rapidă poate observa o confirmare ulterioară, dar aceste loguri nu demonstrează că ea a existat între scanări.
- XPLUSDC, 01.11 15:36:28.756, `logs/botafin.log.3.gz:108`: canonical și regim ALLOW, edge estimat 0,2673%; veto-uri de maturitate și `WAIT_EXPANSION` / `quiet_reclaim_needs_current_expansion_tape_quote_and_book`. Nu modificăm simultan două filtre pentru a cumpăra retrospectiv acest caz.

Valorile expectancy sunt estimări ale modelului euristic, nu profit verificat. Pe întreaga arhivă există 1.335 deschideri counterfactuale cu event-id distinct: advanced/maturity 685, canonical 282, entry drawdown 201, stale rebase 64, live volume 56, live drawdown revalidation 34, market regime 7, historical volume 4, instant execution 1, data-quality pre-inference 1. Numărătorile nu sunt tranzacții independente. Sunt înregistrate și 665 închideri counterfactuale, care nu sunt fill-uri sau SELL reale. Fișierele `FULL_COUNTERFACTUAL_OPENINGS.json` și `FULL_GATE_ALLOW_CASES.json` păstrează probele.

### ETH: un caz concret, nu justificare pentru bypass

02.11 03:08:53.294, `logs/botafin.log.1.gz:4141`; profil detaliat 03:08:53.553, linia 4143: DIRECT_CONTINUATION, directness 87, shakeout 15, distribution 0; edge estimat 0,2929% față de prag 0,075%; probabilitate euristică 0,615 față de 0,54; 173 tranzacții tape/30s, buy ratio 0,8051087, concentrație quote 10s/30s 0,451742, bid-change/10s 3,252764. Celelalte gate-uri shadow permit, dar regimul cere micro-retest la vârful local: `direct_continuation_at_local_peak_requires_live_micro_retest` și `hot_rotation_blocks_direct_peak_chase`. `micro_retest_confirmed=false`.

La 02:00:52.559, `logs/botafin.log.1.gz:1804`, există și veto-uri de confirmare/durabilitate: buy ratio/30s 0,5438, sub 0,60. Cele 509 tranzacții/30s nu compensează singure lipsa presiunii cumpărătoare cerute. Nu confundăm cele două momente.

Ulterior există în mostre un avans de aproximativ 1,46–1,49%, însă la decizia 03:08 ultima mostră de preț anterioară are 46,453s vechime. Nu este ask executabil sincronizat și nu există fill. Orizontul viitor de 12h nu este complet în arhivă. Afirmația „am pierdut un trade net profitabil” rămâne nevalidată.

## Context de piață independent și transfer USDT → USDC

Interpretarea separată a valorilor disponibile atunci: ETH prezenta cumpărători activi și suport de book la 03:08, dar și risc de intrare la maximul local. În lipsa unui retest executabil, există un conflict real între continuare și adversarial selection. La 02:00 participarea nu era la fel de convingătoare. Această interpretare nu folosește avansul ulterior ca feature al deciziei.

Contextul breadth din loguri este condiționat de subsetul observabil; nu îl prezint ca analiză independentă a întregii piețe. Cererile publice pentru aggTrades ETHUSDT și ETHUSDC în minutul deciziei au fost inaccesibile prin instrumentul web; accesul local a avut limită DNS. **Nu am obținut serii independente pentru a valida piața istorică sau cotații în timp real.** Documentația publică este accesibilă, nu și acele răspunsuri de piață.

Codul păstrează separarea `scan_symbol=...USDT` și `trade_symbol=...USDC`, confirmarea perechii și validarea finală a instrumentului tranzacționat. Prețul USDT sau un vector funnel `[base, trade_symbol, trade_price]` nu sunt un ask USDC disponibil la ordin. Pentru evaluarea transferului lipsesc top-of-book sincronizat, spread, impact și starea restricțiilor la fiecare moment. Nu substituim evoluția USDT unui fill USDC.

## Calibrări propuse, neactivate

Contribuția financiară favorabilă/nefavorabilă a unui filtru nu poate fi dovedită prin numărul de veto-uri. Veto-ul pe date lipsă și mecanismele de siguranță au justificare operațională; efectul net al filtrelor de selecție rămâne de testat. Nici regimul și nici maturitatea nu sunt declarate „dăunătoare” doar pentru că blochează multe observații.

| Experiment | Ipoteză / baseline | Date și procedură | Metrici / acceptare |
|---|---|---|---|
| E1 — cadență, implementat tehnic | Aceleași filtre observate la 1s pot surprinde confirmări ratate de apelul la 15s. Baseline V43.1. | Test sintetic cu fereastră validă între secunda 4 și 7; apoi comparație cronologică pe aceeași captură continuă, cu un slot și același capital. | Tehnic: o singură pornire, zero bypass, zero ordine duplicate; fereastra observată înainte de expirare. Financiar: net după fee/slippage, MAE/MFE, drawdown și turnover; încă neexecutat. |
| E2 — disponibilitate focus data | Prioritizarea/retenția abonamentelor poate reduce cazurile de date absente pentru setup-uri mature, fără creșterea orbească a bugetelor 40/16. | Log ACK, schimbări abonament, warmup, ultima tranzacție/depth per simbol; comparație shadow în paralel cu LIVE, pe aceleași date. Separat „neabonat” de „abonat fără tranzacții”. | Acoperire la momentul eligibilității și timp până la date fresh; nicio admitere cu date insuficiente, nicio depășire a bugetelor sau regresie de protecție. Profitul se acceptă numai după costuri și eșantion de confirmare separat. |
| E3 — retest versus continuare | Regula peak/retest poate fi prea restrictivă în unele faze, dar poate evita pierderi mari în altele. Baseline: regula curentă, fără excepție ETH. | Captură micro continuă și execuție realistă USDC; cohorte distincte pe regim/fază; walk-forward cu separare temporală și purjarea orizonturilor suprapuse. Parametri aleși pe train, înghețați înainte de holdout. | Increment net mediu și interval de incertitudine pe sesiuni, expected shortfall, stop/slippage, capital blocat. Acceptare: limita inferioară CI 95% a incrementului net peste zero pe holdout și fără creșterea limitei de risc; altfel nicio activare. |
| E4 — coada pierderilor / eficiența ieșirii | Ieșirea la invalidarea măsurabilă a tezei poate reduce pierderile mari; un stop arbitrar mai strâns poate tăia și câștigătorii. | Fill-uri/fee reale, traiectorii bid/ask și poziție, inclusiv gap/restart; replay comun, apoi shadow. Limita −4% și capul 12h sunt baseline, nu variabile relaxate. | PnL net, MAE, worst trade, expected shortfall, equity drawdown și cost de oportunitate. Acceptare pe holdout ca E3, cu pierderea agregată nedeteriorată și fără ordine neprotejate/duplicate. |

Aceste experimente nu introduc validări prin pierderi reale repetate și nu cer trecerea obligatorie a utilizatorului în PAPER. Cercetarea shadow poate coexista cu o rulare LIVE autorizată. Nu s-a activat automat nicio calibrare parametrică nouă.

100→100.000 USDC în 365 zile presupune aproximativ **1,9106% net compus zilnic**, fără retrageri. Aceasta este aritmetică, nu un randament demonstrat. Targetul 3–6% pe zi nu oferă prin el însuși o regulă de intrare, o limită de pierdere sau o dată când profitul începe. Nu există o strategie garantată; vezi [avertismentul CFTC privind sistemele de trading](https://www.cftc.gov/LearnAndProtect/AdvisoriesAndArticles/fraudadv_tradingsystem.html).

## Teste executate și limite

Rezultatul curent pe sursă: **664 PASS, 0 FAIL, 44 module, 0 tentative de rețea**, inclusiv 16 teste noi V43.2. Testele noi acoperă fereastra scurtă, lipsa inputului nou, noul context, LIVE/PAPER, startup/preflight, ordin incert, outbox/rate-limit, context vechi/viitor, risk guard, sănătatea streamului, concurența a două surse, backoff, deblocarea mutexului după eroare, maturitatea fără incrementări artificiale, API health, oprirea cu worker încă viu și absența reîncercărilor rapide de recuperare equity.

Sunt teste sintetice/controlate; selectarea unui candidat valid în proba de cadență este un fixture, nu un trade istoric validat. Testele existente verifică separat componentele de strategie, partial fills, comisioane, recovery, OCO, persistență și UI. Nu certifică întregul exchange sau profitul.

83 surse Python compilate fără bytecode; auditul static are 0 constatări. Harness-ul JavaScript execută logica UI pe payload-uri Flask reale: 13 scenarii PASS. Este DOM simulat, nu test vizual în Chrome. Verificarea sintaxei scripturilor și verificarea arhivei exacte sunt consemnate în raportul extern de livrare.

Gate-ul integral de release este **FAIL în mediul disponibil**: click 8.4.1/lock 8.4.2; certifi 2026.5.20/2026.7.22; charset-normalizer 3.4.7/3.5.1; idna 3.18/3.19; python-dotenv 1.2.2/1.2.3. Bibliotecile funcționale reale sunt instalate, dar nu în versiunile exacte fixate. Pyright nu este instalat, deci type-check-ul nu este declarat executat. Nu s-au schimbat lock-urile pentru a masca diferențele.

Rularea inițială a găsit patru aserțiuni de identitate UI încă legate de fallback-ul vechii versiuni; identitatea HTML a fost sincronizată și suita a trecut. Rezultatele intermediare sunt păstrate separat de cele finale.

Teste propuse, neexecutate: replay financiar pe tick/orderbook continuu; măsurarea latenței în sistemul LIVE; reconciliere a tuturor comisioanelor și inventarului cu exchange-ul; comparație out-of-sample a calibrărilor E2–E4; test vizual browser și type-check cu mediul complet.

## Livrare, utilizare și rollback

Arhiva este proiectul complet, fără chei și fără state/loguri LIVE incluse accidental. Păstrează fișierele baseline-ului și documentele istorice. Detaliile testării după extragerea arhivei, SHA256 și manifestul exact sunt în raportul extern. Nu se acordă calificativ „LIVE verificat pe cont” sau „profitabilitate validată”.

Nu porni simultan V43.1 și V43.2 pe același cont. Pentru upgrade, păstrează copia V43.1 și configurația/starea ACTUALĂ, oprește controlat procesul vechi și folosește același runtime actual sau migrează-l numai după oprire. Nu restaura starea veche din arhiva de dovezi și nu șterge inventarul/ordinele existente. Schema poziției nu este schimbată; startup reconciliation rămâne obligatoriu. Credențialele personale rămân locale. Portul 5051 și identitatea de lock a contului se păstrează.

Rollback-ul cadenței: `BOTAFIN_ENTRY_REEVALUATION_ENABLED=0`, apoi restart controlat cu aceeași stare actuală. Revine apelul pe scanare; filtrele și managementul poziției rămân aceleași. Rollback de cod: V43.1 păstrat separat, după reconcilierea stării/ordinelor actuale; nu un snapshot istoric.

Prioritatea următoarei analize este să măsurăm câte setup-uri mature sunt evaluate cu tape/depth fresh și câte confirmări scurte există efectiv între scanări. Dacă toate porțile continuă să blocheze, această informație trebuie să conducă experimentul de strategie; numărul de trade-uri nu este criteriu suficient de succes.

## Skilluri consultate efectiv

Master Project Orchestrator a selectat, fără delegare automată: Entry Quality & Timing Specialist și Strategy Research & Optimization Specialist pentru diagnostic/calibrare; Senior Python Engineering pentru implementare; QA & Regression Testing Engineer pentru verificări; Release & Version Management Engineer pentru proveniență/livrare. Pentru acestea au fost consultate `SKILL.md`, contractele și protocoalele relevante, cu reutilizarea lecturilor deja făcute în conversație unde este indicat în registru.

Au fost reutilizate probele investigației deja efectuate cu Advanced Log Forensics Analyst, Repository Forensics & Code Auditor, Observability & Logging Engineer, Temporal Signal Intelligence și Market Data Engineering Specialist. Acest lucru nu înseamnă consultarea tuturor competențelor din catalog. Registrul cu fișiere și hash-uri este `ORCHESTRATION_AND_SKILLS.json` din audit.

Documentație externă consultată pentru sursele lipsă: [Binance Market Data Only](https://github.com/binance/binance-spot-api-docs/blob/master/faqs/market_data_only.md), [Binance Public Data](https://github.com/binance/binance-public-data/blob/master/README.md). Accesul la documentație nu dovedește acces la datele istorice solicitate.
