# Publicarea TEKEL 43.8 pe GitHub

Data pregătirii: 1 decembrie 2026. Destinație autorizată: repository-ul privat `CiunguletAntonio/Valken-s-B`.

## Proveniență și domeniu

Sursa este ultima arhivă de proiect livrată, `TEKEL_V8_23_43_8_STREAM_TIME_ADMISSION_CONTRACTS.zip`, SHA-256 `b0456f287a3636a7dab5a5bc607f966fd8f07edcadbd5e6ae6741a01db6360d8`. Arhiva are 156 fișiere. Publicarea păstrează conținutul a 155 dintre ele, inclusiv toate cele 100 fișiere Python, template-ul UI, testele, fixture-urile și documentația istorică. Singura excludere este `.env`; se păstrează `.env.example` cu secrete goale. Fișierele noi sunt README-ul repository-ului, `.gitignore`, acest document, `GITHUB_SOURCE_MANIFEST.json`, `release_live.env.example` și `validate_github.sh`.

Manifestul GitHub listează hashurile fișierelor sursă. Modurile POSIX sunt cele din manifestul de release original. Manifestul de release 43.8 rămâne neschimbat: acesta descrie distribuția originală și payload-ul instalatorului, nu întreaga structură a repository-ului. Fișierele adăugate pentru GitHub nu modifică logica de trading și nu fac parte din payload-ul de upgrade existent. `release_live.env.example` este copia identică a profilului original cu chei goale, redenumită pentru a nu fi încărcată automat de aplicație. `validate_github.sh` o folosește exclusiv în copie temporară, apoi apelează validatorul original cu mediul moștenit curățat de variabile Binance/BOTAFIN.

La începutul publicării, repository-ul conținea deja un README minimal și o copie ZIP a livrării. Istoricul existent și arhiva încărcată anterior se păstrează. `.gitignore` exclude arhivele viitoare; nu elimină fișiere deja urmărite. ZIP-ul original include un `.env` cu chei goale și profil LIVE; clona surselor nu include `.env` și setup-ul folosește exemplul cu LIVE dezactivat.

Încărcarea prin interfața web GitHub poate înregistra scripturile ca fișiere fără bit executabil. Comenzile documentate folosesc explicit `bash` sau Python. Pentru lansare prin dublu click pe macOS, restaurează permisiunile locale:

```bash
chmod +x *.sh *.command
```

Instalatorul de upgrade folosește modurile POSIX din manifestul de release pentru fișierele instalate. Publicarea nu schimbă configurația, jurnalele, starea, procesele sau ordinele instanței existente.

## Dovezi și limite

Validarea originală din 24 noiembrie a legat exact SHA-ul arhivei de 820 teste Python trecute, 15 scenarii DOM și Pyright fără erori sau avertismente, într-un mediu izolat fără ordine reale. Rezultatele publicării sunt verificări de integritate și distribuție distincte de acel baseline. Nu prezintă un nou test Binance LIVE sau o validare a randamentului.

La pregătire, comanda directă `validate_release.sh` pe surse fără `.env` a produs 814 teste trecute și șase eșecuri: testele istorice cer profilul LIVE original, dar sandboxul avea numai exemplul safe. Acest rezultat este păstrat ca probă locală. Comanda documentată pentru clona GitHub este `validate_github.sh`; ea pregătește profilul public în copie și nu rescrie configurația locală. Nu transforma șablonul LIVE în configurație activă pentru a rula teste.

Auditul ulterior din 28 noiembrie a identificat defecte încă necorectate, inclusiv acceptarea unor fill-uri inconsistente în scenarii sintetice, o fereastră între ultima verificare a datelor și BUY, probleme de reconectare și discrepanțe de observabilitate/contabilitate/UI. Publicarea acestei versiuni nu reprezintă rezolvarea lor. Raportul integral și logurile rulajului rămân în livrarea de audit locală; logurile, soldurile și starea actuală nu se publică aici.

Datele de audit istorice deja incluse în arhiva sursă sunt păstrate pentru proveniența proiectului. Ele pot conține simboluri, timpi și rezultate istorice și nu trebuie confundate cu inventarul actual ori cu un bilanț verificat al contului. Nicio cheie API reală nu este necesară pentru această publicare.

## Revenire

Publicarea păstrează istoricul Git existent. Pentru revenirea surselor folosește un commit de revert, fără rescrierea istoricului. Pentru o instalare locală existentă, folosește backup-ul și comanda de rollback produse de `install_update_mac.sh`; păstrează starea actuală și nu restaura snapshoturi istorice de cont. Publicarea Git nu instalează automat o versiune pe cont.
