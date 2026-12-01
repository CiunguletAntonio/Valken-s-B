# TEKEL 43.6 — LIMIT fix și buget de risc

`TEKEL_V8_23_43_6_FIXED_LIMIT_AND_RISK_BUDGET` continuă distribuția 43.5 folosită în rularea LIVE din 10–16 noiembrie 2026. Raportul rundei și manifestul de validare sunt livrate separat.

## Ordine și execuție

- Un BUY confirmat primește un singur **LIMIT SELL GTC** pentru cantitatea netă disponibilă, rotunjită în jos la lotul Binance. Prețul este media ponderată BUY × 1,015, rotunjită în sus la tick. Ținta măsoară variația brută de preț. Netul depinde de comisioane și fill-uri.
- Pentru ordine noi, OCO, runner, extinderea și repricing-ul fallback sunt dezactivate. Un OCO sau LIMIT vechi deja acceptat este reconciliat pe ID-urile originale. Migrarea suspendă orice resubmit nou de OCO în recovery. Stările ambigue cer dovada ordinelor și inventarului.
- Stopul software declanșează traseul MARKET la −2,00% brut, după 30 s și cu bază BUY verificată. Monitorul confirmă starea ordinului și separă lotul vândut de cel rămas înaintea ieșirii. Traseul adaptiv rămâne disponibil pentru invalidări strategice și orizontul absolut LIVE de 12 ore. Limita software depinde de proces, cotații și Binance. Într-un gap sau la lichiditate insuficientă, fill-ul poate depăși pierderea modelată.

## Sizing LIVE

Suma se plafonează simultan la 98% din USDC liber, la bugetul individual de 1,25% și la bugetul zilnic rămas. Pierderea modelată folosește 2,00% stop, 0,20% comisioane configurate dus-întors și o rezervă de slippage de 0,30 puncte procentuale. La 100 USDC și fără pierderi în ziua UTC, ordinul maxim modelat este 50 USDC. La 19,7640 USDC disponibil integral, plafonul modelat este 9,88 USDC și intrarea se oprește la minimul intern de 10 USDC.

Bugetul zilnic pornește de la 2,5% din primul sold liber confirmat și persistat pentru ziua UTC. Pierderile nete ale zilei reduc suma disponibilă pentru un nou BUY. Jurnalul zilnic incomplet sau comisionul neprețuit blochează sizing-ul în acea zi. PnL cu fill-uri exacte și comisioane terțe evaluate estimativ rămâne etichetat ca estimare în registru. Un drawdown confirmat de cel puțin 8% față de maximul istoric al equity blochează BUY-ul fără să oprească managementul unei poziții. Calculul equity include activele Spot marcate și fluxurile externe pot altera comparația. Păstrează starea actuală a contului pentru reconciliere.

Verificarea anterioară ordinului testează loturile și valoarea minimă pentru BUY, LIMIT SELL și scenariul de stop MARKET. Aceasta este o estimare înainte de fill. Binance aplică filtrele sale la execuție. UI distinge limita de profit pe exchange, monitorul software, un OCO moștenit și blocajul de equity.

## Semnal și validare

Analiza USDT și confirmarea USDC folosesc aceleași filtre de bază. Ținta mai scurtă micșorează avantajul net modelat. Telemetria arată când plafonul de edge al modelului rămâne sub pragul filtrului. Referința existentă de lichiditate folosește în continuare plafonul nominal de cash. Calibrarea pe MFE rămâne shadow, iar PAPER are portofel și mecanică de stop/sizing separate și servește drept simulare, cu ținta de profit actualizată. Nu există o estimare validată a randamentului versiunii.

## Instalare și rollback

Verifică hash-ul ZIP și folosește un director separat. În fereastra de migrare păstrează o copie a configurației locale, a stării curente și a jurnalului, verifică ordinele și inventarul din Binance și păstrează un singur proces per cont. Completează cheile local în configurația 43.6. Un `.env` vechi poate eșua verificarea politicii noi. Snapshoturile din arhiva de analiză sunt istorice. Pentru rollback folosește binarul/sursa din arhiva 43.5 cu starea și ordinele reconciliate curente. O revenire la 43.5 readuce politica veche de risc și OCO pentru noile tranzacții, deci tratează-o separat de diagnosticul operațional.
