# TEKEL V43.2 — primul trade, diagnostic și candidat tehnic V43.3

## Decizia integrată

**Pierderea ZEC a expus o problemă economică și de management, nu o dovadă că botul avea nevoie doar de mai multe intrări.** Cadența rapidă funcționează: selecție→fill aproximativ 0,437s. Calculul de admitere folosește însă o probabilitate euristică și un downside estimat fără o distribuție condiționată validată pe politica de ieșire executată. Managementul poate ține o poziție deteriorată până la stopul software, înainte ca ieșirile strategice să devină eligibile.

V43.3 este un **candidat tehnic**, cu șase corecții de contract/audit și parametrii financiari păstrați. Avantajul financiar al strategiei rămâne **NEEDS_VALIDATION**. Pierderea raportată poate apărea din nou cu această geometrie; corecțiile tehnice nu sunt prezentate drept remediu validat al profitabilității.

Decizii:

1. Probabilitățile euristice și „edge”-ul curent sunt tratate ca proxy-uri, cu ipotezele economice expuse explicit în logul BUY. Nu creștem probabilitatea artificial pentru a compensa costul unui stop mai larg.
2. Regândim împreună detecția, invalidarea, ieșirea și bugetul de risc. Max hold 12h nu constituie singur justificare pentru un minimum strategic de 4h sau pentru invalidare parțială abia la 10h.
3. Varianta experimentală de ieșire mai devreme rămâne INCONCLUSIVE. Datele arată atât pierderi potențial reduse, cât și un câștigător istoric tăiat; nu există PnL net counterfactual complet și nici holdout independent.
4. Păstrăm mecanismele funcționale: confirmările live, filtrele, preflight/recovery, un slot, protecția ordinelor, separarea LIVE/PAPER, persistența și plafonul temporal 12h. Nu activăm un filtru „seller fragile” doar fiindcă ZEC pierzător avea această etichetă.
5. Recomandarea este păstrarea capitalului suplimentar în afara strategiei până la validarea contractului economic și a bugetului de pierdere. Nu există dovadă pentru 3–6% net zilnic.

## Proveniență, perioadă și acoperire

Arhiva furnizată: `/Users/ciunguletantonio/Downloads/tekel43_2_work/logs_tekel43_2_work.zip`, 23.922.366 bytes, SHA256 `9d081d06abf98a2b5c347358982490bef18f4407d4e308d919068b2772880105`, 18 fișiere utile, separat de metadatele macOS.

Codul instalat și ultima livrare V43.2 corespund pentru sursele verificate; `app.py` SHA256 `52509ed3ad30512b6513d50b5fb3e00b6b1c74c845bd32872ff9053e9c6b588e`. Modul este LIVE, PAPER dezactivat. Credențialele nu sunt incluse în livrare și nu au fost folosite pentru ordine sau pentru accesul contului.

Jurnal principal: **02.11.2026 13:56:18.416–21:31:38.423, Europe/Bucharest UTC+2**, 24.464 înregistrări structurate. Funnel: 1.159 cicluri structurale, 244 simboluri, 49 emise, 42 cu matrice de admitere, zero cicluri cu reconstrucție incompletă. Cele 12.420 înregistrări `active_trade_in_progress_shadow_not_due` sunt observații de pauză între scanările shadow, nu scanări independente și nu simboluri respinse. Există 312 chei de deschidere counterfactuală și o selecție LIVE: ZECUSDC.

Inventarele de fișiere și tabelele complete sunt livrate în audit: `INPUT_INVENTORY.json`, `SOURCE_INSPECTION_INVENTORY.json`, `SYMBOLS_ALL.csv`, `PER_SYMBOL_FUNNEL.json`, `PER_SYMBOL_GATES.json`. Citirea codului a fost detaliată pe traseele afectate; celelalte componente sunt inventariate și testate în limita suitei existente. Nu declarăm audit integral al tuturor liniilor, modelelor ML sau componentelor neinspectate.

## Reconstrucția ZECUSDC

| Moment | Eveniment / dovadă | Interpretare |
|---|---|---|
| 15:37:37.814 | `logs/botafin.log.2.gz:6901`, alert_created | Fresh Momentum Ignition; seller fragile, fără higher-low, clean≈0,401; f3h≈+0,917%, f2h≈+0,759%, f1h≈+0,656%, f30m≈+0,723%. |
| 15:40:40.517 | finalist LIVE selectat | Semnalul evoluase spre reclaim_continuation. Prima detecție→BUY≈185s include maturizarea; nu este latență de submit de 185s. |
| 15:40:40.801 | buy_decision_explained, snapshot de decizie | DIRECT_CONTINUATION; f30m≈+1,176%, seller încă fragile, held_reclaim_zone=false, low_not_breaking=false. Existau confirmări micro reale, dar nu toate dimensiunile structurale erau constructive. |
| 15:40:40.805 | `logs/botafin.log.2.gz:7734`, BUY submit | BUY market, identitate rezervată și persistență înainte de efectul extern. |
| 15:40:40.955 / log 15:40:41.334 | fill / `log.2.gz:7743` | 0,015 ZEC @1265,16; quote 18,9774 USDC. |
| 15:40:41.873 | `log.2.gz:7746` | LIMIT SELL pe cantitatea integrală @1290,47, aproximativ +2%. Nu există OCO negativ inițial. |
| Ulterior | MFE observat +0,8568% | Nu a atins triggerul +1,2% pentru decizia de profit/OCO. MFE nu reprezintă profit realizat. |
| 17:52:57.715 | `logs/botafin.log.1.gz:6017` | Pierdere mark≈−0,9611%, sănătate degraded, structural≈0,20, cinci dimensiuni negative; politica de timp continua HOLD. |
| 19:21:09.869 | `logs/botafin.log:2593` | Mark≈−3,5624%, încă HOLD înainte de floor. |
| 19:21:13.881 | `logs/botafin.log:2598` | Emergency loss circuit breaker: mark1214,33, price return≈−4,01767%. |
| 19:21:14.154 / 14.687 | `botafin.log:2601/2602` | Cancel protecție existentă / market SELL submit. |
| 19:21:14.920 / log 15.215 | fill / `botafin.log:2606` | SELL 0,015 @1211,26, quote18,1689; hold13233,965s, aproximativ3h40m34s. |
| 19:21:15.254 | `botafin.log:2607` | Recovery DEFENSIVE / strict_premium, hard_block=false. |

### Execuție, inventar și PnL

Quote-ul micro USDC de la intrare avea age≈0,1006s, last1264,50/bid1264,51/ask1264,94. Fill1265,16 este aproximativ +0,0174% peste acel ask; execuția de intrare nu explică pierderea principală. Nu deținem o traiectorie independentă de book pentru a atribui exact această diferență mișcării pieței versus impactului.

Buy/sell 0,015 sunt consistente pentru acest lot; comisioanele sunt în BNB, astfel încât nu reduc direct cantitatea ZEC. Rezidualul lotului este zero în contabilitatea furnizată. Aceasta nu reprezintă reconciliere curentă a întregului cont.

Cashflow brut: 18,1689−18,9774=**−0,8085 USDC**. Comisioane BNB convertite estimativ: aproximativ **0,02642556 USDC**. Net raportat: **−0,83492556 USDC / −4,39645%**, cu cost basis18,990888994 inclusiv buy fee. Flags: `pnl_estimated=true`, `fee_valuation_estimated=true`, `accounting_degraded=true`; conversia folosește `historical_1m_close_BNBUSDC`. Nu publicăm netul ca verificat exact. Ledgerul exportat nu conține toate identificatoarele fill-urilor necesare unei reconcilieri independente.

Mișcarea simplă a prețului fill BUY→SELL este **−4,2603307%**. Câmpul jurnalului gross_pnl_pct≈−4,2573% are alt denominator, care include buy fee; nu este aceeași metrică. Stop nominal−4%→trigger−4,01767%→fill-price−4,26033%→net estimat−4,39645%. Între trigger și fill sunt aproximativ1,039s. Fără bid/ask sincronizat la trigger/submit, diferența nu poate fi numită integral „slippage”: mișcarea pieței, spread-ul, impactul și latența nu sunt separate exact.

Un stop este o condiție de declanșare, nu un preț net garantat; vezi [Binance Spot Glossary](https://github.com/binance/binance-spot-api-docs/blob/master/faqs/spot_glossary.md). În această bază, limita negativă era software, cu LIMIT de profit inițial pe exchange.

## Probleme prioritizate și clasificarea concluziilor

### P1 — Contractul economic al intrării nu este validat pe ieșirea executată

FAPT: probabilitatea brută0,834 vine din formula deterministă `0,67 + (directness82−shakeout0−distribution0)/500`. Nu este o frecvență empirică de succes. Expectancy aplică shrink/cap și folosește efectiv **p=0,615**, upside **1,83%**, adverse proxy **1,5%**, cost total **0,292%**: `.615*.0183 − .385*.015 − .00292 = +.0025595`, aproximativ+0,256%.

FAPT: `tekel_unified_decision.py::build_net_executable_expectancy`, în baza V43.2 liniile606–616, construiește downside din MAE estimat și un floor `target*.75`; nu există în aceste probe o distribuție condiționată legată de barrier-ul și durata ieșirii efective. Artefactul de calibrare după trade are `INSUFFICIENT_DATA`, un rezultat, effective_sample_count0,85, fără grupuri/holdout validate.

SENSIBILITATE, nu backtest: dacă păstrăm p/upside/cost și înlocuim downside cu4%, formula devine **−0,70655%**; breakeven ar necesita aproximativ73,619% la upside1,83%, respectiv71,533% la2%. Media condiționată a pierderilor poate fi diferită de hard stop. Problema este lipsa estimării și a contractului de etichetare coerent, nu o teoremă că expected_loss trebuie întotdeauna egal cu stopul.

DECIZIE: noul audit expune separat modelul și stresul la stop, fără a transforma acest stres în gate automat sau a crește p ca să obținem BUY. Reconstrucția viitoarei strategii trebuie să folosească probabilitate și distribuții de rezultat etichetate pe aceeași politică de invalidare/ieșire/cost.

### P1 — Fereastră de invalidare nepotrivită pentru un impuls estimat la10minute

FAPT: entry expected_time_to_MFE=600s. `tekel_adaptive_hold_engine.py` din V43.2, liniile424–458 și615–621, impune floor4h pentru ieșiri non-emergency. Partial-MFE failure, liniile547+, cere minimum normal_horizon10h. MFE ZEC0,8568% este peste maximele ramurilor no-followthrough/early-failure, dar sub profit trigger1,2%. Ramura care îl poate acoperi strategic este prea târzie pentru acest trade.

FAPT: `assess_thesis_progress`, liniile888–938, condiționează FAILED/NEW_CYCLE/DEGRADING de praguri ale MFE istoric/expectedMFE. După progres0,8568 din1%, aceste tranziții pot rămâne imposibile chiar când MAE depășește mult estimarea și prețul curent este negativ. Este o problemă distinctă de aliasul remediat.

DECIZIE: progresul istoric, progresul păstrat și invalidarea curentă trebuie separate în metodologia nouă. Nu prezentăm simpla reducere a unui timer drept soluție. Logica autoritară de ieșire și plafonul12h rămân explicit neschimbate în candidatul tehnic; problema economică este încă deschisă.

### P1 — Controalele denumite daily/drawdown au semantică soft

Codul actual `app.py:1287–1352`, `refresh_equity_drawdown_guard`, `register_closed_trade_outcome_locked` și `_daily_risk_block_reason_locked` arată că −2,5% daily și −8% equity sunt în principal praguri consultative/recovery. O singură pierdere mare nu armează automat un halt daily/global; state-ul post-trade păstrează stop_until0 și recovery90minute. Catastrophic/repeated-loss guards rămân distincte.

Trebuie corectată interpretarea incompletă a acestor valori din raportarea anterioară: citirea unui prag din config nu dovedește că reprezintă un buget hard de pierdere. Un guard pe PnL realizat nici nu poate împiedica singur pierderea primului trade în desfășurare.

Alocarea98% și un singur slot nu sunt riskbudget1,25%; dynamic sizing este dezactivat. ZEC a cheltuit18,9774 din20,26176716 USDC, circa93,66%, după rotunjire/filtre, sub bugetul19,85. La alocare98% și stop4%, scenariul ideal este deja3,92% din freeUSDC înainte de costuri; nu este plafon garantat. Pentru un riskbudget ilustrativ1,25%, un stop4% ar permite aproximativ6,33USDC la sold20,26, sub minimul local10USDC. Nu rezolvăm infezabilitatea prin inventarea capitalului sau rotunjire în sus.

DECIZIE DE ARHITECTURĂ: bugetul hard trebuie separat de recovery și calculat în USDC/equity cu risc deja angajat și costuri. Noul buget și migrarea semanticii trebuie adoptate explicit; nu activăm tăcut alt sizing sau alte praguri financiare în V43.3.

### P2 — Contracte de date și observabilitate corectate

1. `THESIS_VALID_BUT_STALLED` era normalizat ca UNKNOWN. V43.3 îl mapează la STALLED. Schimbă interpretarea structurală; nu declarăm singură această corecție drept soluție a ieșirii ZEC.
2. Dict-ul trimis din clasificatorul instant spre lifecycle/path omitea `ret_3s` și `spread_pct`. Snapshot-ul ZEC avea valori reale0,00079145 și0,000339995, însă path-ul păstra default0/0. Acum valorile sunt propagate. Poate modifica admiterea în alte cazuri; nu există cauzalitate demonstrată pentru pierderea acestui ZEC.
3. Prima familie a semnalului era suprascrisă cu familia curentă. Crearea/rebase-ul păstrează acum originea ciclului; alertele legacy fără dovadă explicită rămân cu origine necunoscută.
4. Matrix logging putea suprima o fereastră all-ALLOW mai scurtă decât heartbeat-ul. În această rulare sunt zero matrice all-ALLOW logate, dar există BUY cu snapshot complet. Zero în logul throttled nu dovedește bypass sau zero admitere. V43.3 urmărește separat starea observată, rearmează după BLOCK suprimat și separă research de LIVE; repetarea în aceeași fereastră rămâne deduplicată.
5. `buy_decision_explained` include auditul model versus exit-policy și stresul economic, cu `diagnostic_only_no_admission_authority` și limitările statistice explicite.
6. Nested execution_accounting provenea dinaintea conversiei finale BNB, în timp ce top-level net folosea conversia ulterioară. Acum snapshot-ul inițial se păstrează separat, iar vizualizarea finală copiază strict sumele/quality finale. Nu recalculăm PnL și nu promovăm ESTIMATED la EXACT.

Drift guard-ul selecție→BUY amestecă în prezent prețul ROW USDT cu last USDC; include basis între piețe și timp. Este raportat ca problemă de contract rămasă, fără contribuție demonstrată la pierdere. Nu pretindem că simpla redenumire a prețului o rezolvă.

## Piață și metodologie independentă de scoring

La detecție existau trend/momentum pozitive pe orizonturile logate. La BUY existau buyer dominance și suport/refill real, 17 aggTrades/30s și buy ratio≈0,9845; existau simultan seller fragile, lipsa unui higher-low/held reclaim zone și volum verde≈45,6%, red-volume-decay≈1,54. Interpretarea separată: un burst cumpărător susținea continuarea pe termen scurt, dar nu demonstra o structură recuperată durabilă. Nu este dovedit că un top local putea fi identificat atunci.

Breadth-ul folosit de model era aproximativ97,5% pozitiv30m/1h, `CONSTRUCTIVE/hot_rotation`, dar calculat pe subsetul rolling observabil, nu automat pe toate cele244. Reprezentativitatea și denominatorul trebuie verificate înainte de a folosi acest context ca proxy de piață generală.

Cererile independente de klines1m pentru ZECUSDC/ZECUSDT/BTCUSDT au eșuat local cu eroare DNS; endpoint-ul prin web a fost inaccesibil. **MARKET_DATA_UNAVAILABLE** pentru verificarea independentă a pieței istorice și a cotațiilor curente. Nu emit BUY curent și nu substitui un preț dintr-un rezultat de căutare. Interpretarea de mai sus este limitată la valorile timestampate din arhivă.

Transferul este USDT analiză→USDC execuție. Quote-ul de execuție a fost fresh USDC; câmpurile de detecție/seleție au problemele de etichetare menționate. Nivelurile de invalidare și spațiul până la rezistență trebuie exprimate pe instrumentul executabil și același timestamp; datele actuale nu permit refacerea completă a book-ului pe ambele instrumente.

## Replay executat și opțiuni nepromovate

Agentul de exit a reconstruit **876/876** heartbeat-uri ZEC cu paritate baseline pentru acțiune, stare, structural health și probabilitățile raportate. Alias-only, eliminarea numai a veto-ului final4h și combinația lor nu schimbă ieșirea.

F2: o excepție de timp pentru partial-MFE failure, păstrând predicatele numerice și confirmările existente, ar confirma o ieșire la18:24:58.172, mark≈−2,0314%. Acesta este preț proxy, nu fill sau net realizat. În regresia istorică, aceeași variantă ar tăia un ZEC ulterior câștigător de≈+2,10% la mark≈−0,5268%; WLD și INJ ar putea avea efecte opuse favorabile.

Regresia acoperă7.853 snapshot-uri/8trasee, numai7 din cohorta principală32;25 lipsesc. Datele fuseseră deja inspectate și unele reconstrucții istorice nu au paritate completă. Nu sunt holdout independent. Nu calculăm profitul ipotetic al reinvestirii capitalului eliberat fără date și fill-uri.

**Verdict: INCONCLUSIVE, fără promovare financiară.** Tăierea unui câștigător este o contraprobă importantă; nu demonstrează singură că EV agregat ar fi mai rău. Nu activăm o variantă doar pentru că ar fi redus pierderea ultimului ZEC.

## Protocolul de reconstrucție a strategiei

| Experiment | Ipoteză și baseline | Date/procedură | Acceptare |
|---|---|---|---|
| E1 — contract comun de trade | Baseline V43.2 are probabilitate/barrier/horizon nelegate de exit. Un plan comun poate produce evaluări economice coerente. | Familie setup, nivel de invalidare structurală USDC, cost/liq la intrare, timer și exit-policy versionate; etichete TP/invalidare/timp pe aceleași quote-uri. | Toate etichetele și replay-ul respectă contractul; nicio probabilitate folosită ca empirică fără calibrare. Net expectancy se estimează abia pe rezultate comparabile. |
| E2 — invalidare versus retest sănătos | Progresul MFE istoric poate masca giveback-ul; un retest valid poate recupera. | Separăm MFE istoric, progres păstrat, adverse curent, buyer/book support și pierderea structurii. Variantele sunt preînregistrate și comparate pe aceleași trasee, fără prag ales din ZEC. | Holdout temporal/regim separat; intervalul inferior95% al incrementului net peste0, fără deteriorare materială a expected shortfall/drawdown și fără vânzări duplicate/neprotejate. F2 actual nu îndeplinește criteriul. |
| E3 — contribuția detecției | Fragilitatea structurii ar putea avea contribuție nefavorabilă în unele familii. | 163 alerte pe42simboluri:15fragile,78strong,70constructive. Control pentru regim/fază/lichiditate; ablații și interacțiuni pe grupuri, nu fiecare tick ca observație independentă. | Îmbunătățire netă după toate costurile, robustă la perturbații rezonabile și pe sesiuni independente; nu doar win rate sau număr de BUY. |
| E4 — buget hard și fezabilitate | Recovery nu substituie limita financiară. | Risk mode explicit, freeUSDC, open risk rezervat, comisioane și stres; minNotional/step-size; maxconcurență existentă. | Nu depășește bugetul nominal la planificare; infezabilitatea blochează cu motiv, fără inventarea capitalului. Gap/slippage rămân raportate ca risc de depășire. Valorile bugetului trebuie stabilite explicit. |
| E5 — context și transfer | Un subset selectat poate distorsiona breadth; basis poate distorsiona drift. | Univers eligibil fixat point-in-time, masca de acoperire/staleness, breadth general separat de finalist; quote-uri USDT/USDC sincronizate și referință de selecție USDC. | Paritate pe timestampuri și unități, efect net pe holdout, fără creșterea cotei API sau folosirea datelor viitoare. |

Protocol comun: costuri și capital identice, un slot, cronologie păstrată, walk-forward purjat pentru orizonturi suprapuse, rezultate agregate pe sesiuni/opportunity-cycle cu bootstrap pe blocuri. Metrici: PnL net/equity, expectancy net, drawdown, expected shortfall, MAE/MFE, capital blocat, turnover, latență și fee drag. Rezultatele cu fee estimate sunt separate de rezultatele reconciliate. Numărul de teste sau trade-uri nu înlocuiește un interval de incertitudine.

100→100.000 USDC în365zile cere aproximativ1,9106% net compus zilnic, fără retrageri. Este aritmetică, nu randament demonstrat. 3–6% pe zi nu poate deveni un quota care forțează intrări sau mărește riscul; [CFTC precizează că sistemele de trading nu garantează profit](https://www.cftc.gov/LearnAndProtect/AdvisoriesAndArticles/fraudadv_tradingsystem.html).

## Testare, review și limite de livrare

Suita pe sursă: **680 PASS / 0 FAIL, 45 module, zero tentative de rețea**, inclusiv16 teste noi. 85 fișiere Python compilate, audit static0. Testele de contract folosesc un fixture public ZEC și contabilitate controlată; nu demonstrează profit. Verificarea exactă a ZIP-ului și harness-ul UI sunt în raportul extern de livrare.

Au fost folosiți efectiv trei agenți: intrare/strategie, exit/accounting și risc/red-team. Review-urile sunt separate de implementator, cu contextul conversației disponibil; nu sunt blind și nu reprezintă trei strategii independente validate. Review-ul implementării a verificat separat accounting/alias și input/lineage/payoff/logging; constatările de rearmare și separare pe moduri au fost corectate și retestate. Aria neinspectată nu primește calificativ PASS.

Gate-ul integral de release rămâne FAIL în mediul disponibil pentru diferențele față de lock ale cinci pachete; Pyright lipsește. Nu au fost schimbate lock-urile ca să mascăm problema. Harness-ul UI este DOM simulat cu payload-uri Flask reale, nu test vizual de browser. Nu s-au trimis ordine și nu s-a instalat V43.3 pe cont.

Date lipsă: account-trade/fill IDs complete și reconcilieri exchange, conversie BNB exactă la momentul fee, top-of-book sincronizat continuu, trasee lipsă pentru25/32trades, holdout neatins, piață externă timestampată. Defectele economice de mai sus rămân deschise până la satisfacerea protocolului, chiar dacă testele tehnice trec.

## Skilluri consultate efectiv

Coordonator: Master Project Orchestrator; Professional Financial Market Analyst; Adaptive Strategy Calibration Engineer. Au fost reutilizate ghidurile Senior Python Engineering, QA & Regression Testing și Release & Version Management deja citite în conversație pentru implementare și livrare.

Agent intrare: Entry Quality & Timing; Strategy Research & Optimization; Momentum Lifecycle & Exhaustion. Agent exit: Advanced Log Forensics; Financial Accounting & PnL Integrity; Trade Lifecycle & State Machine. Agent risc: Quantitative Risk Management; Independent Technical & Trading Red-Team; Statistical Validation & Experiment Design. Registrele cu documente și hash-uri sunt în audit.

## Folosirea candidatului și rollback

Configurația distribuită rămâne LIVE=1/PAPER=0, credențiale goale, aceleași valori financiare. Nu a fost activată o calibrare experimentală. Documentele V43.2 sunt păstrate ca istoric; raportul curent este acesta.

Nu rula două versiuni pe același cont. Pentru migrare păstrează configurația personală și starea ACTUALĂ după oprirea controlată, cu startup reconciliation. Arhiva de dovezi nu este o stare de restaurat în cont. Rollback de cod: V43.2 păstrat separat și aceeași stare actuală reconciliată; nu restaura un snapshot istoric. Noile câmpuri de audit sunt aditive, iar mecanismele de execuție/recovery rămân proprietarii ordinelor.
