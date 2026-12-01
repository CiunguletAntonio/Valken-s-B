# TEKEL 43.5 — Recuperare, izolare și integritatea deciziilor

Versiune declarată: `TEKEL_V8_23_43_5_RECOVERY_AND_DECISION_INTEGRITY`. Baza este codul din `tekel43_4_work` analizat anterior, care declara 43.3. Raportul integrat și logurile din 2–9 noiembrie 2026 sunt dovezile de intrare.

## Schimbări

| Componentă | Corecție | Efect |
|---|---|---|
| Stare și restart | Scorul runner este validat ca întreg cu semn. Snapshotul este validat înainte de înlocuire atomică. Un load respins păstrează fișierul și blochează deciziile de startup până la reconciliere. | Istoricul, cost basis-ul, lotul și contoarele de risc pot supraviețui scorurilor negative valide. Snapshotul NEAR deja trunchiat nu recuperează singur informația pierdută. |
| Lot la restart | În cazul unui LIMIT bot-owned cu surplus liber sub pragul de dust, recovery verifică BUY/SELL, fill-uri și comisioane de bază, apoi delimitează cantitatea. | O sumă totală apropiată de cantitatea ordinului nu substituie cantitatea blocată. Excedentul neatribuit nu intră în lotul de vânzare. |
| Selectare și trasabilitate | Research și shadow pot observa un rebase și un finalist fără a comite rebase-ul sau a consuma hold-ul LIVE. Alertă, ciclu și prețuri au provenance distinctă. Snapshotul include `volume_state` și `age_sec` folosite în replay. | Decizia executabilă are ownership explicit, iar o alertă resetată nu își pierde originea observabilă. |
| Ieșire exactă | Minimum incremental edge este aplicat promovării OCO. Feed-ul stale, tape/depth indisponibile sau economie neverificabilă păstrează LIMIT-ul existent și întrerup confirmările. Evidența proaspătă și slabă poate folosi fallback-ul existent. | Cazurile ALGO și OCO cu avantaj negativ pot fi reproduse offline, fără anulare a ordinului pe bază de date lipsă. |
| Payoff și calibrare | Artefactul calculează statisticile realizate pe ramuri de ieșire, după deduplicare pe `close_id`, cu numărul evaluărilor estimate. Calibrarea bazată pe maximul observat rămâne shadow inclusiv după restart. | Motorul nu promovează automat o probabilitate construită pe o etichetă care nu demonstrează execuția și ordinea target/stop. |
| UI/API | Dashboard-ul distinge LIMIT de profit, stop pe exchange, monitor software, date vechi și recovery. Cantitatea urmărită vine din ultima observație SELL validă și proaspătă, legată de identitatea ordinului. Ținta afișată de +2% are bază brută. | Un heartbeat recent nu confirmă un ordin vechi și un LIMIT de profit nu acoperă pierderea. |

Politica de comparație păstrează ținta brută inițială +2%, triggerul runner +1,2%, fallback-ul +1,2–1,5%, OCO cu trigger la +1%, stopul software −4%, orizontul 10–12h, alocarea fixă 98% și un singur slot. Protecția inițială la pierdere continuă să depindă de monitorul software. Un stop-market pe exchange reprezintă o altă politică, iar triggerul și fill-ul au prețuri distincte. [Binance Spot glossary](https://developers.binance.com/en/docs/products/spot/faqs/spot_glossary) · [Filtrele Binance Spot](https://github.com/binance/binance-spot-api-docs/blob/master/filters.md).

## Dovezi și promovare

- Regresiile tehnice acoperă state roundtrip și refuzul snapshotului invalid, fill-uri și dust la restart, izolarea evaluatorilor, păstrarea originii, ALGO stale, pragul OCO și maparea dashboard-ului.
- Replay-ul payoff din cele 12 închideri ale auditului dă patru fallback, un LIMIT inițial, două OCO floor, două timeout și trei stopuri. Acesta este un rezumat descriptiv al eșantionului. Comisioanele BNB rămân evaluate estimativ.
- Profitabilitatea, semnalele respinse și un stop inițial on-exchange necesită replay cu bid/depth și costuri, un singur slot, ordine în timp și date ulterioare. Evaluarea de calibrare compară Brier și log-loss cu priorul pe holdout cronologic, cu purge pentru etichete suprapuse. Promovarea cere expectancy netă pozitivă și risc de coadă controlat. [Documentația privind calibrarea probabilităților](https://scikit-learn.org/stable/modules/calibration.html) · [Cercetare despre supraoptimizarea backtesturilor](https://escholarship.org/uc/item/4w1110bb).

## Migrare și rollback

1. Confirmă prin sursa exchange poziția, tipul și statusul ordinelor, fills, cantitatea disponibilă și eventualul surplus. Dacă runtime-ul este în recovery și costul/ora BUY lipsesc, lotul rămâne nereconciliat până la dovezi pe IDs.
2. Folosește un folder separat și păstrează codul anterior, configurația curentă și o copie a stării efective. Migrarea este o operațiune separată de validarea offline.
3. Dacă este necesar rollback, întâi reconciliază starea și ordinele curente. Versiunea veche respinge scoruri negative pe care 43.5 le acceptă. Revenirea binarului peste o stare nouă fără verificarea compatibilității poate repeta incidentul de restart.
