# TEKEL V8.23.43.7 — univers și watchlist

Versiune: `TEKEL_V8_23_43_7_UNIVERSE_WATCHLIST_FIX`.

Proiect complet pentru Binance Spot USDC, actualizat din ultima livrare TEKEL43.6. Include aplicația, UI, API, modulele de risc/execuție/persistență, scripturile Mac, dependențele fixate și testele. Arhiva nu include cheile utilizatorului, solduri sau starea unui cont.

## Instalare peste proiectul existent

1. Oprește procesul TEKEL43.6 din terminalul în care rulează, cu `Ctrl+C`. Oprirea aplicației nu reprezintă închiderea poziției în Binance; nu șterge starea și nu anula ordinele ca pas de instalare.
2. Dezarhivează `TEKEL_V8_23_43_7_UNIVERSE_WATCHLIST_FIX.zip` în Downloads, lângă directorul `tekel43_6_work`.
3. Rulează:

```bash
bash /Users/ciunguletantonio/Downloads/tekel43_7_work/install_update_mac.sh /Users/ciunguletantonio/Downloads/tekel43_6_work
bash /Users/ciunguletantonio/Downloads/tekel43_6_work/start_live_mac.sh
```

Instalatorul înlocuiește codul în directorul existent. Numele directorului poate rămâne `tekel43_6_work`; aplicația, verificarea dependențelor și UI vor raporta43.7. Astfel calea stării și a jurnalelor rămâne aceeași. `.env`, cheile, `logs`, istoricul, bugetele de risc și `.venv` ale proiectului existent sunt păstrate. Instalatorul refuză actualizarea dacă lock-ul procesului este încă ocupat și creează un backup recuperabil al fișierelor înlocuite.

Instalarea nu pornește automat aplicația sau ordine. A doua comandă pornește profilul LIVE existent, cu verificările obișnuite de configurare și reconciliere. Interfața este disponibilă la adresa afișată la pornire.

Pentru o verificare fără instalare:

```bash
python3 /Users/ciunguletantonio/Downloads/tekel43_7_work/tekel_update_installer.py --target /Users/ciunguletantonio/Downloads/tekel43_6_work --check-only
```

La o instalare nouă, fără un proiect existent, folosește `bash setup_mac.sh`, completează local configurația și apoi `bash start_live_mac.sh`. Arhiva are credențiale goale. Nu restaura stări vechi din arhivele de audit.

## Modificări implementate

### Clasificarea produselor leveraged

Filtrul lexical de sufix elimina greșit JUP și SYRUP. Clasificarea folosește acum identități exacte ale produselor leveraged istorice. Pe metadata analizată, universul crește244→246, adăugând numai JUP și SYRUP. Verificarea ambelor perechi active, lichiditatea și toate celelalte filtre rămân în flux.

Catalogul explicit are50produse și surse în cod. Produsele viitoare necesită revizuirea acestui catalog; terminația numelui unui activ nu este o clasificare economică suficientă.

### Expirarea overlap-hold pentru tape și depth

Propunerile minore de watchlist și reprioritizarea topului depth nu mai sunt respinse nelimitat. Hold-ul folosește bugetele operaționale deja existente: maximul dintre stabilizarea configurată și warm-up-ul tape/depth. Sunt păstrate limitele, protecția împotriva churn-ului, pin-ul poziției active și verificarea datelor înainte de BUY.

### Identitatea versiunii și instalarea

Backend-ul, UI și verificările de mediu raportează aceeași versiune43.7. Instalatorul verifică hash-urile payload-ului, păstrează configurația și runtime-ul țintei și oferă rollback pentru cod. Schema stării rămâne12; nu este introdusă o migrare financiară sau o resetare a risk guards.

## Politici financiare păstrate

Nu au fost schimbate pragurile de strategie, modelul expectancy, targetul LIMIT brut1,5%, stopul software, formula de sizing, minimul ordinului, limitele zilnice/DD sau politica LIVE/PAPER. Configurația actuală a utilizatorului rămâne autoritatea în instalarea peste proiectul existent.

Remedierea universului și a abonamentelor face datele accesibile corect; nu reprezintă o garanție de BUY sau de profit. Problemele de candle parțial, folosirea sloturilor înainte de filtrele ieftine și calibrarea economică din audit sunt propuneri separate și nu au fost activate în această versiune.

## Verificare și proveniență

Manifestul `TEKEL_V8_23_43_7_MANIFEST.json` identifică fișierele distribuției și payload-ul permis instalatorului. Rezultatele acestei versiuni se livrează separat în raportul de validare43.7; documentele43.6 și mai vechi sunt păstrate ca istoric, nu drept rezultate curente.

Verificarea integrală a copiei, într-un mediu cu ambele lockfile-uri și Node disponibil:

```bash
PYTHON_BIN=.venv/bin/python bash validate_release.sh
```

Testele rulează într-o copie izolată, cu cheile eliminate și rețeaua blocată pentru execuțiile testelor de produs. Nu s-a efectuat un test de ordin LIVE pentru livrarea acestei arhive.

## Rollback

Oprește procesul, apoi folosește calea backup-ului afișată de instalator:

```bash
python3 tekel_update_installer.py --target /Users/ciunguletantonio/Downloads/tekel43_6_work --rollback /calea/backup-ului
```

Rollback-ul restaurează codul și păstrează starea financiară curentă. Schema rămâne compatibilă12; la pornire se aplică reconcilierea obișnuită. Nu suprascrie starea curentă cu un snapshot mai vechi.

Skilluri consultate pentru livrare: Master Project Orchestrator, Release & Version Management Engineer, Senior Python Engineering, Configuration, Secrets & Cybersecurity Engineer și QA & Regression Testing Engineer. Baza celor două remedieri este auditul16–18noiembrie și verificarea independentă a pieței, nu o calibrare a pragurilor după ultimele rezultate.
