# Nezávislá kontrola testov aplikácie Stowmesh pre čítačky

Dátum: 12. 12. 2026 · Commit: `b3a4330` (vetva `main`) · Rozsah: `app/test/`, `app/lib/` (len čítanie), `tools/app_gate.py`

Overovacie testy: vetva `claude/inspiring-ramanujan-xti6w5`, priečinok `app/test_review/`
(https://github.com/pietrobb/StowMesh/tree/claude/inspiring-ramanujan-xti6w5/app/test_review)

## Zhrnutie

Testy chránia pred chybami z pilotu dobre: všetkých 11 scenárov aj 1 000 behov simulátora prechádza, aj na rozmere
Zebry. Simulujú však inú čítačku a iný server, než sú v sklade:

1. **Testy nebežia na Zebre.** Všetky testy správania aj simulátor bežia na obrazovke 412×1600 dp. Kompaktné rozloženie
   pre čítačku kontroluje len `zebra_layout_test`, a to iba či sa obrazovka zmestí.
2. **Falošný server je ochotnejší ako skutočný.** Nestráca odpovede na načítanie (GET) a nekontroluje nálepky. Práve
   preto testy prehliadli **chybu, ktorá zapíše vychystanie dvakrát** (A1).
3. **Simulátor väčšinu času stojí pri štítku balíka.** Až 78 % jeho krokov pripadá na „naskenuj štítok balíka“. Krok
   počtu, otázka a „Skúsiť znova“, kde vznikli nálezy z pilotu, dostanú spolu len 5 %.
4. **Oprava klávesnice z pilotu je len pri vychystávaní.** Na inventúre, príjme a zaskladnení klávesnica čítačky pri
   počte stále nefunguje (A2).
5. **Výsledok brány závisí od počítača.** Brána nepripína verziu Flutteru, preto na inom počítači to isté APK môže
   prejsť aj neprejsť (G1).

Spolu: 10 chýb v aplikácii (A1–A10), 9 slabých miest v testoch (T1–T9) a 4 nálezy v bráne (G1–G4). 18 overovacích
testov dnes zlyháva, každý potvrdzuje jeden nález.

## Odporúčané poradie

| Poradie | Čo | Nálezy | Prečo práve teraz |
|---|---|---|---|
| 1 | Opraviť dvojité vychystanie po stratenom načítaní | A1 | Tichá chyba v zásobách, stačí výpadok Wi-Fi |
| 2 | Klávesnica (číslice, Enter) na inventúre, príjme a zaskladnení | A2 | Rovnaká chyba ako v pilote, na ďalších obrazovkách |
| 3 | Pripnúť Flutter, kontrolovať `pubspec.lock` po testoch | G1 | Inak brána nedáva rovnaký výsledok na každom počítači |
| 4 | Falošný server: stratené GET, kontrola nálepky a úlohy, 500, 401 | T2 | Bez toho simulátor nenájde triedu chýb typu A1 |
| 5 | Simulátor: rozmer Zebry v bráne, vyváženie stavov, kontrola miesta a balíka | T1, T3, T5 | Simulátor dnes skúša hlavne krok štítku balíka |
| 6 | Sken počas otázky, Späť pri otázke, uzavretie balíka s otázkou, zámok orientácie | A3, A4, A7, A8 | Drobné opravy, každá je jeden „nereaguje“ v sklade |
| 7 | Simulátor pre inventúru, potom príjem | časť 4 | Najčastejšie ručne zadávané počty |

Každý nález podľa vášho pravidla „najprv červený scenár“ už má červený test v `app/test_review/`. Po oprave sa
test presunie do `app/test/`.

## Ako som postupoval

- Prečítal som celý kód obrazovky vychystávania, spoločné časti (`work_steps.dart`, `scan.dart`, `scan_bar.dart`,
  `api.dart`, `session.dart`, `main.dart`), falošný server a všetky testy, ktoré zadanie menuje.
- Testy som spúšťal na **Flutter 3.50.3 / Dart 3.14.3, Linux**. Nainštalovaná bola aktuálna stabilná verzia, ktorá je
  novšia ako tá vaša (váš `pubspec.lock` zodpovedá inému SDK), pozri G1. Základný beh `flutter test` dal 214 prešlo
  a 6 zlyhalo. Všetkých 6 bolo v `zebra_layout_test` a príčinou bolo prostredie, nie aplikácia (T7).
- Každý nález v aplikácii som overil vlastným testom. Testy sú v `app/test_review/`, mimo `app/test/`, aby nezatvorili
  bránu. Spustenie: `cd app && flutter test test_review/`. Červený test znamená, že nález platí.
  - `pick_gaps_test.dart`: R1 až R10, situácie pri vychystávaní,
  - `keypad_other_screens_test.dart`: klávesnica na inventúre, príjme a zaskladnení,
  - `situations_test.dart`: P1 až P6, dve čítačky, falošný server, rukavice, otočenie displeja, otázka a
    „Skúsiť znova“ na Zebre,
  - `monkey_review_test.dart`: kópia `operator_monkey_test` s meraním pokrytia stavov, s rozmerom Zebry (`ZEBRA=1`)
    a so skutočnými písmami.
- Kód aplikácie som nemenil.

**Overené** znamená, že som nález potvrdil spusteným testom (názov testu je uvedený). **Domnienka** znamená, že nález
vychádza z čítania kódu alebo zo znalosti zariadenia a nespúšťal som ho.

---

## Prehľad

| # | Závažnosť | Stav | Nález |
|---|---|---|---|
| **A1** | kritická | overené | Stratené načítanie po zapísanom vychystaní vyzerá ako neúspech; druhé Enter zapíše druhý kus |
| **T1** | kritická | overené | Testy správania aj simulátor bežia na 412×1600 dp, nikdy na Zebre (320×533 dp, kompaktné rozloženie) |
| **A2** | vysoká | overené | Inventúra, príjem a zaskladnenie: číslice z klávesnice sa stratia, Enter nepotvrdí |
| **A3** | vysoká | overené | Sken počas otázky po vychystaní zmizne bez zvuku, vibrácie a hlásenia |
| **T2** | vysoká | overené | Falošný server je ochotnejší ako skutočný (GET sa nestráca, nálepka sa nekontroluje, …) |
| **T3** | vysoká | overené | Záverečná kontrola simulátora overuje len množstvá, nie miesto, balík ani obrazovku |
| **T4** | vysoká | overené (kód) | `pumpAndSettle` po každom kroku: „neopatrný skladník“ okrem `impatient` nikdy nekoná počas čakania |
| **G1** | vysoká | overené | Brána nepripína verziu Flutteru; `pub get` prepíše `pubspec.lock` až po kontrole čistoty stromu |
| **T5** | vysoká | overené | Simulátor strávi 78 % ťahov pri štítku balíka; počet 2,6 %, otázka 1,2 %, „Skúsiť znova“ mimo štítka 1,4 %; niektoré ťahy nepoužije nikdy |
| **A4** | stredná | overené | „Uzavrieť balík“ bez otázky, na Zebre 8 dp (≈ 1,3 mm) od „+“ |
| **A5** | stredná | overené | Hranica 80 ms v `KeyboardWedge`: číslica a rýchly Enter sú „sken“, sken s výpadkom sa zapíše do počtu |
| **A6** | stredná | overené | 401 alebo vypršaná nečinnosť počas „Skúsiť znova“: odhlásenie bez slova, krok sa zahodí |
| **A7** | stredná | overené | Tlačidlo Späť zavrie otázku po vychystaní bez odpovede |
| **A8** | stredná | overené | Orientácia nie je zamknutá; na šírku obrazovka pretečie o 46 px |
| **T6** | stredná | overené | Ostatné obrazovky sa testujú cez `tester.enterText`, ktorý obchádza klávesnicu čítačky |
| **T7** | stredná | overené | `zebra_layout_test` potichu meria písmom Ahem, keď nenájde súbor písma; pokrýva len vychystávanie a menu |
| **G2** | stredná | overené (kód) | Pečiatka brány nie je chránená; `--seeds 1` vyrobí platnú pečiatku; nahrávanie kontroluje len človek |
| **G3** | stredná | domnienka | Žiadny beh na zariadení alebo emulátore (DataWedge, skutočné udalosti kláves, softvérová klávesnica) |
| **A9** | nízka | overené | HTTP 500 bez JSON: hlásenie „HTTP 500“ a krok bez „Skúsiť znova“ |
| **A10** | nízka | overené / domnienka | Štítok balíka ako GS1-128 s AI (00) sa neprijme |
| **T8** | nízka | overené (kód) | Kontrola „odmietnutie má hlásenie“ prejde aj pri zelenom hlásení |
| **T9** | nízka | overené (kód) | Simulátor používa stále tie isté semienka 1…N |
| **G4** | nízka | overené (kód) | Simulátor v bráne len pre vychystávanie, len na rozmere telefónu |

Zelené kontroly (správanie je správne, ale nič v `app/test/` ho nestráži): odpoveď po 20 s, teda po limite 15 s,
vedie ku „Skúsiť znova“ a krok sa zapíše raz (R6). Riadok vychystaný na inej čítačke zobrazí „Úloha je už uzavretá“ a
aplikácia prejde na ďalší riadok (P1). Otázka a „Skúsiť znova“ sa na Zebre pri písme ×1,15 zmestia (P5, P6). Tieto
testy odporúčam presunúť do `app/test/`.

---

## Chyby v aplikácii (nie v testoch)

Píšem ich samostatne, ako ste chceli. Každú sprevádza test, ktorý dnes zlyháva. Podľa vášho pravidla „nález = scenár,
ktorý najprv zlyhal“ ich môžete prevziať do `operator_mistakes_test.dart`.

### A1 — Stratené načítanie po zapísanom vychystaní vyzerá ako neúspech (kritická, overené)

- **Kde:** `app/lib/screens/pick_order.dart:343-346` (`_after`: `ok(text)` a potom `guard(_load)`),
  `pick_order.dart:78-79` (`_load` chybu zobrazí cez `fail`), `app/lib/widgets/work_steps.dart:51-59`
  (`fail` zmaže `info`).
- **Čo je zle:** Vychystanie sa zapíše, ale odpoveď na následné `GET /v1/work/pick` sa stratí. Obrazovka potom ukáže
  červené „Server nie je dostupný…“ a ten istý artikel, a v kroku počtu ponúkne tlačidlo **„POTVRDIŤ 1 ks“** bez
  „Skúsiť znova“. Zelené „Vychystané 1 ks“ zmizne. Skladník takú obrazovku nemá ako odlíšiť od neúspešného vychystania.
- **Prečo na tom záleží v sklade:** Skladník má v ruke 1 kus z 2, Wi-Fi na konci uličky vypadne práve po zápise.
  Vidí chybu a tlačidlo potvrdiť, preto stlačí Enter znova. Server dostane nový krok s novým ID a zapíše druhý kus
  (`pickedQty {7: 2}`). Systém tak eviduje 2 vychystané kusy a v balíku je 1. Pri celom množstve skutočný server
  druhý pokus odmietne („Úloha je už uzavretá“), takže skladník dostane aspoň mätúce hlásenie. Pri čiastočnom
  vychystaní je výsledkom tichá chyba v zásobách.
- **Prečo to testy nenašli:** `FakeServer.loseNextAnswer` stráca len odpovede **príkazov** (`fake_server.dart:588`),
  nikdy GET (pozri T2).
- **Test:** `test_review/pick_gaps_test.dart`, „R2 pick written, reload lost“. Wrapper `Wifi` v `review_helpers.dart`
  stratí jednu odpoveď GET.

```dart
testWidgets('R2 pick written, reload lost: the screen does not look like the pick failed', (tester) async {
  final (server, hub, wifi, _, _) = await openPick(tester, twoRows()..askAfterPick = null);
  await scan(tester, hub, '000000000000000123');
  await scan(tester, hub, 'A-01-02');
  await scan(tester, hub, '8580000000001');
  await key(tester, LogicalKeyboardKey.digit1);        // only 1 of 2 on the shelf
  wifi.loseNextGet = '/v1/work/pick';                  // the pick is written, the reload is lost
  await key(tester, LogicalKeyboardKey.enter);
  expect(server.pickedQty, {7: 1});
  final confirm = find.byKey(const Key('pick.confirm'));
  if (confirm.evaluate().isNotEmpty && tester.widget<ButtonStyleButton>(confirm).onPressed != null) {
    await key(tester, LogicalKeyboardKey.enter);       // "it did not go through" -> again
  }
  expect(server.pickedQty, {7: 1});                    // today: {7: 2}
});
```

Návrh opravy (len smer): keď sa po zapísanom kroku nepodarí načítanie, nechať na obrazovke potvrdenie
„Vychystané 1 ks“ a ponúknuť „Načítať znova“, nie krok počtu. Prípadne vyradiť vychystaný riadok z `_rows` lokálne
ešte pred načítaním.

### A2 — Inventúra, príjem, zaskladnenie: klávesnica čítačky pri počte nefunguje (vysoká, overené)

- **Kde:** `app/lib/screens/count.dart`, `receive.dart`, `putaway.dart` (a podľa kódu aj `returns.dart`,
  `loans.dart`). `onKey` má len `pick_order.dart:118`. Pole počtu (`QtyField`, `work_steps.dart:212`) nemá
  `autofocus` ani `onSubmitted`.
- **Čo je zle:** Číslice z klávesnice Zebry sa bez zameraného poľa stratia bez akéhokoľvek znaku: `KeyboardWedge` ich
  pošle do `ScanHub.keys` a `ScanListener.onKey` ich zahodí. Enter nič nepotvrdí. Skladník musí ťuknúť do poľa. Vtedy
  aplikácia vyžiada softvérovú klávesnicu (`testTextInput.isVisible == true`), ktorá na 533 dp vysokom displeji zakryje
  približne polovicu obrazovky. Ani potom Enter nepotvrdí a skladník musí ťuknúť na „Potvrdiť“.
- **Prečo na tom záleží v sklade:** Je to presne nález z pilotu „zasekol sa pri zadávaní počtu“, opravený len pri
  vychystávaní. Pri inventúre sa počet zadáva vždy (naslepo, bez návrhu), a teda najčastejšie.
- **Prečo to testy nenašli:** `count_test`, `receive_test`, `putaway_test`, `returns_test` a `loans_test` zadávajú počet
  cez `tester.enterText`, ktorý pole sám zameria a text doň vloží (T6).
- **Test:** `test_review/keypad_other_screens_test.dart`. Zlyhá všetkých 5 testov (count, receive, putaway, podržaný
  Enter na zaskladnení, Enter po ťuknutí do poľa).

```dart
testWidgets('count: the counted quantity typed on the keypad, Enter confirms', (tester) async {
  final (server, hub) =
      await _open(tester, FakeServer()..userCommands = ['count_scan', 'finish_location'], 'menu.count');
  await scan(tester, hub, 'A-01-02');
  await scan(tester, hub, '8580000000001');
  await key(tester, LogicalKeyboardKey.digit1);
  await key(tester, LogicalKeyboardKey.digit2);
  expect(_field(tester, 'count.qty'), '12');           // today: ''
  await key(tester, LogicalKeyboardKey.enter);
  expect(server.sent('count_scan'), hasLength(1));     // today: 0
});
```

### A3 — Sken počas otázky po vychystaní zmizne bez znaku (vysoká, overené)

- **Kde:** `app/lib/widgets/scan_bar.dart:145-148`. Pri otvorenom paneli otázky nie je obrazovka „na vrchu“
  (`_onTop == false`), takže sa vykoná `return` bez `busyInput`. Panel `PadAnswer` (`scan_bar.dart:181`) počúva len
  klávesy, nie skeny. Rovnaké tiché zahodenie nastane pri každom inom modálnom okne: ručné zadanie kódu, výber dátumu,
  otázky na iných obrazovkách.
- **Čo je zle:** Sken počas otázky „Bol to posledný kus …?“ nevyvolá zvuk, vibráciu ani hlásenie. Vo vašom zázname
  (`ui_log`) sa objaví len ako `scan` a chýba pri ňom `busy_input`.
- **Prečo na tom záleží v sklade:** Skladník otázku prehliadne a už skenuje ďalšie miesto. Sken nič nespraví a
  aplikácia „nereaguje“. Je to ten istý vzor ako na videu z pilotu, keď musel ťukať 3- až 4-krát.
- **Test:** `pick_gaps_test.dart`, „R1 scan while the question … is open“.

```dart
testWidgets('R1 scan while the question "last piece?" is open is not lost without a sign', (tester) async {
  final (server, hub, _, _, _) = await openPick(tester, twoRows());
  await scan(tester, hub, '000000000000000123');
  await scan(tester, hub, 'A-01-02');
  await scan(tester, hub, '8580000000001');
  await key(tester, LogicalKeyboardKey.enter);            // pick -> question
  uiLog.queue.clear();
  await scan(tester, hub, 'B-05-01');                     // already at the next place
  expect(_busyInput(), isNotEmpty);                       // today: nothing, no buzz, no text
});
```

### A4 — „Uzavrieť balík“ jedným ťuknutím, 8 dp od „+“ (stredná, overené)

- **Kde:** `pick_order.dart:500-521` (na Zebre `IconButton` „+“ s rozmerom 44×44 dp a hneď vedľa „Uzavrieť“),
  `pick_order.dart:363` (`_closeParcel` sa nepýta).
- **Čo je zle:** Na Zebre je „+“ na x 152–196 dp a „Uzavrieť“ na x 204–312 dp. Medzera má 8 dp, čo je pri 160 dp na
  palec asi 1,3 mm. Ťuk 10 dp vpravo od okraja „+“ uzavrie balík uprostred dokladu bez otázky.
- **Prečo na tom záleží v sklade:** V rukaviciach je dotyk široký okolo 10–15 mm. Skladník chce založiť nový balík a
  omylom uzavrie rozbalený, potom musí lepiť a skenovať ďalší štítok. Doklad tak má zbytočne 2 balíky.
- **Test:** `situations_test.dart`, „P3 Zebra: "+" and "close parcel" …“.

### A5 — Hranica 80 ms v `KeyboardWedge` (stredná, overené)

- **Kde:** `app/lib/scan.dart:162` (`typed = 80 ms`), `scan.dart:219-246`.
- **Čo je zle:**
  1. Číslica a Enter stlačené do 80 ms (napríklad v rukaviciach takmer naraz) sa vyhodnotia ako sken „1“. Skladník
     dostane hlásenie **„Iný artikel: 1“** a počet sa nezmení (R8).
  2. Klávesnicový (Bluetooth) skener, ktorému sa uprostred kódu oneskorí znak o viac ako 80 ms (Android je zaneprázdnený
     alebo slabé BT), vytvorí v kroku počtu množstvo **„8580000“** a zvyšok `000001` vyhodnotí ako sken (R9).
     Server to zrejme odmietne ako `over_pick`, no pri menšom čísle by prešlo.
- **Prečo na tom záleží:** Testy posielajú klávesy v presných odstupoch falošného času (5 ms skener, 150 ms človek).
  Na zariadení odstupy kolíšu.
- **Testy:** `pick_gaps_test.dart`, R8 a R9. Rovnaký problém nastane aj vtedy, keď sa profil DataWedge nevytvorí
  (`APP_ALREADY_ASSOCIATED`) a Zebra prejde na predvolený profil s výstupom ako klávesy bez Enteru na konci. Kód potom
  skončí ako „ručne napísané“ číslice. To je **domnienka**, závisí od nastavenia DataWedge na vašich zariadeniach.

### A6 — Odhlásenie počas „Skúsiť znova“ bez slova (stredná, overené)

- **Kde:** `app/lib/app_scope.dart:171` (401 → `sessionExpired`), `app/lib/session.dart:212` (po návrate z pozadia
  po limite nečinnosti → `logout`), `app/lib/main.dart:88` (`popUntil` zavrie obrazovku).
- **Čo je zle:** Ak čaká krok bez odpovede (`pending`) a (a) server ukončí reláciu (prihlásenie na inej čítačke,
  admin) alebo (b) sa čítačka vráti z vrecka po 31 minútach, aplikácia ukáže prihlásenie **bez vysvetlenia**. ID
  čakajúceho kroku sa stratí. Ak sa krok medzičasom zapísal a skladník ho po prihlásení zopakuje, ide o nový krok.
- **Testy:** `pick_gaps_test.dart`, R3 (401) a R4 (lifecycle `paused` → +31 min → `resumed`).
- **Návrh:** pred odhlásením uložiť čakajúci krok s jeho ID a po prihlásení ho poslať znova, alebo aspoň zobraziť
  „Posledný krok (vychystanie 2 ks BRZ-100) nemusel prejsť, over ho“.

### A7 — Tlačidlo Späť zavrie otázku bez odpovede (stredná, overené)

- **Kde:** `work_steps.dart:164` (`isDismissible: false` zakáže len ťuk mimo panela, systémové Späť panel zavrie),
  `pick_order.dart:357` (`if (yes == null) return;`).
- **Čo je zle:** Pri Späť zmizne otázka „Bol to posledný kus?“, `answer_check` sa nepošle a pokračuje sa na ďalšie
  miesto. Signál pre zásoby sa stratí bez stopy.
- **Test:** `pick_gaps_test.dart`, R5 (`tester.binding.handlePopRoute()`).

### A8 — Otočenie displeja (stredná, overené)

- **Kde:** `AndroidManifest.xml:15` (`configChanges` obsahuje `orientation`), v kóde nie je
  `SystemChrome.setPreferredOrientations`.
- **Čo je zle:** Na šírku (533×320 dp) krok počtu pretečie o 46 px (`RenderFlex overflowed by 46 pixels on the
  bottom`).
- **Prečo na tom záleží:** Čítačka v ruke sa nakloní, auto-rotate býva zapnuté a obrazovka sa rozpadne uprostred
  kroku.
- **Test:** `situations_test.dart`, P4. Riešenie je zamknúť orientáciu na výšku. Tak to robí väčšina aplikácií pre
  MC3300x.

### A9 — HTTP 500 bez JSON (nízka, overené)

- **Kde:** `api.dart:21` (`isUnanswered` je len 0/502/503/504), `api.dart:115`, `app_scope.dart:158`.
- **Čo je zle:** Skladník uvidí text „HTTP 500“ a krok sa zahodí bez „Skúsiť znova“. Ak server spadne až po
  commite, ďalší pokus pôjde s novým ID kroku.
- **Test:** `pick_gaps_test.dart`, R7 (`server.proxyNextAnswer = 500`).

### A10 — Štítok balíka ako GS1-128 (nízka, overené / domnienka)

- **Kde:** `pick_order.dart:15` (`^[0-9]{18}$`).
- **Čo je zle:** Štítok SSCC vytlačený ako GS1-128 s AI (00) dá po `cleanScan` hodnotu `00` + 18 číslic. Aplikácia ju
  odmietne ako „nie je štítok balíka“ (R10).
- **Domnienka:** Záleží na tom, aké štítky naozaj tlačíte. Ak len 18 číslic bez AI, nález neplatí.

---

## 1. Chýbajúce scenáre obsluhy

| Situácia zo zadania | Stav | Kde v návrhu |
|---|---|---|
| Aplikácia ide do pozadia uprostred kroku, displej zhasne | odhlásenie a strata kroku po limite nečinnosti | A6, R4 |
| Prihlásenie vyprší počas práce (401) | bez vysvetlenia, krok sa stratí | A6, R3 |
| Dve čítačky na tom istom doklade | funguje, ale netestuje sa | P1 |
| Otočenie displeja | pretečie | A8, P4 |
| Systémové okno Androidu cez aplikáciu | domnienka: stav `inactive` nič nerobí, ale Späť zavrie otázku | A7, R5 |
| Sken počas otvorenej otázky | zmizne potichu | A3, R1 |
| Veľmi rýchle skeny za sebou | čiastočne pokrýva `busy_feedback_test` (iný kód počas čakania raz); v simulátore nie | T4 |
| Iná predpona alebo neviditeľné znaky | `cleanScan` má jednotkový test; simulátor ich nikdy nepošle; GS1 AI (00) nie | A10, T5 |
| Rukavice (veľké a nepresné ťuknutia) | ťuk vedľa „+“ uzavrie balík | A4, P3 |
| Slabý signál, odpoveď po 10–15 s, timeout | funguje (R6), simulátor má najviac 4 s | R6, T4 |
| Server vráti 500 alebo nezmysel | „HTTP 500“, bez „Skúsiť znova“ | A9, R7 |
| Strata odpovede na GET | **dvojité vychystanie** | A1, R2 |
| Klávesnicový skener s výpadkom, rýchly Enter | časť kódu sa zapíše do počtu | A5, R8, R9 |

Ďalšie scenáre, ktoré odporúčam doplniť (domnienky, neoverené):

- **Batéria a výmena batérie uprostred kroku** (MC3300x má vymeniteľnú batériu, pri výmene aplikácia skončí).
  Čakajúci krok žije len v pamäti a pri `AppLifecycleState.detached` sa stratí. Test: krok čaká na „Skúsiť znova“,
  potom sa celá aplikácia postaví znova (`pumpWidget` novej `StowmeshApp` s tým istým `MemoryStore`). Očakávanie:
  aplikácia vie o neistom kroku.
- **Spúšť skenera počas ťuku** (jedna ruka drží spúšť, palec ťuká). Kombinácia sken a ťuk v tom istom snímku sa nikde
  netestuje.
- **Ručné zadanie kódu** (`scan.manual`) počas čakania na server. Okno sa otvorí aj pri `busy` a sken z neho prejde
  cez `ScanHub` až po zatvorení.

## 2. Slabé kontroly

### T3 — Záverečná kontrola simulátora overuje len množstvá (vysoká, overené)

- **Kde:** `operator_monkey_test.dart:285-289` a `finish()` na riadkoch 230-262.
- **Čo chýba:**
  - Kontroluje sa `server.pickedQty == {7: 2, 8: 1}`, nie **odkiaľ** sa vychystalo (`location_id` / `tag_code`) ani
    **do ktorého balíka** (`parcel_id`).
  - Simulátor medzi chybami skenuje `TG0000000026` (nálepku brzdových platničiek). Aplikácia vezme ľubovoľnú nálepku
    a prejde na počet, falošný server pri `tag_code` nekontroluje nič (P2). Filter sa tak „vychystá z nálepky brzdových
    platničiek“ a test prejde. Meranie: v 41 z 1 000 behov (časť „Meranie simulátora“).
  - `finish()` vráti `true`, keď server nemá riadky a na obrazovke nie je `pick.confirm`. Neoveruje, že obrazovka
    ukazuje „Doklad VY-001 je vychystaný“. Pri A1 by tak prešiel aj zaseknutý stav.
  - Neoveruje sa počet a obsah `answer_check` (otázka zodpovedaná dvakrát alebo vôbec).
- **Navrhnutá kontrola:** na koniec každého behu doplniť

```dart
// every accepted pick came from where the goods lie, into a parcel of this order; the screen says done
const placeOf = {7: 101, 8: 102}, itemOf = {7: 40, 8: 41};
const tagItem = {'TG0000000026': 40, 'TG0000000034': 41};
for (final c in server.sent('pick').where((c) => server.acceptedSteps.contains(c['step_id']))) {
  final task = c['task_id'] as int;
  final tag = c['tag_code'] as String?;
  expect(tag == null ? c['location_id'] == placeOf[task] : tagItem[tag] == itemOf[task], isTrue,
      reason: 'pick of task $task from ${c['location_id'] ?? c['tag_code']}\n${run.report}');
  expect(server.parcels.values.any((p) => p['parcel_id'] == c['parcel_id'] && p['outbound_order_id'] == 3), isTrue);
}
expect(find.text('Doklad VY-001 je vychystaný'), findsWidgets, reason: run.report);
```

(`acceptedSteps` je nová množina ID krokov v `FakeServer`, do ktorej sa pridá každý krok uložený v `_steps`.)

### T5 — Kam sa simulátor dostane a kam nie (vysoká, overené)

- **Kde:** zoznam ťahov `operator_monkey_test.dart:190-225`.
- **Čo chýba (z kódu):** ťuk na `pick.short` (otázka „Nenašiel som“ a `pick_short`; záverečné
  `expect(server.sent('pick_short'), isEmpty)` je preto takmer vždy splnené samo od seba), ťuk na
  `pick.close_parcel_now` (uzavretie balíka uprostred dokladu, A4), ručné zadanie kódu (`scan.manual`), tlačidlá −/+
  pri počte, otázka „koľko zostalo“ (`askAfterPick` je vždy `'empty'`), odpoveď 202 / `expired` (`replanFirstPick`,
  `expireFirstPick` sa v simulátore nezapínajú), sken počas otázky (A3), Späť (A7), pozadie (A6), otočenie (A8), kódy
  s predponou AIM, malými písmenami alebo medzerami.
- **Meranie:** rozdelenie stavov a ťahov naprázdno je v časti „Meranie simulátora“.
- **Navrhnuté ťahy** (k zoznamu `moves`):

```dart
() => tap('pick.short'),                                   // + finish(): row back to the list on "Nie"
() => tap('pick.close_parcel_now'),
() => tapNear('pick.new_parcel', spread: 15),              // gloves: ±15 dp around the centre
() async { log.add('scan while asked'); if (has('ask.yes')) await scan(place); },
() => scan(' ]C0${place.toLowerCase()}\r'),                // prefix, lower case, CR
() async { log.add('back'); await tester.binding.defaultBinaryMessenger.handlePlatformMessage('flutter/navigation',
    SystemChannels.navigation.codec.encodeMethodCall(const MethodCall('popRoute')), (_) {}); await settle(); },
() async { log.add('server asks remaining'); server.askAfterPick = {'question': 'remaining', 'qty': '3',
    'location_id': 101, 'item_id': 40}; },
() async { log.add('replan'); server.replanFirstPick = true; },
() async { log.add('lose reload'); server.loseNextGet = true; },          // needs T2
```

### T6 — Ostatné obrazovky sa testujú cez `enterText` (stredná, overené)

- **Kde:** `count_test.dart` (7×), `loans_test.dart` (7×), `returns_test.dart` (4×), `receive_test.dart` (2×),
  `putaway_test.dart` (2×). Klávesnicu čítačky (`startKeyboard`, `sendKeyEvent`) používajú len testy vychystávania a
  `scan_focus_test`.
- **Čo je zle:** `tester.enterText` pole zameria a text doň vloží. Na čítačke to tak nefunguje (A2).
- **Navrhnutý test:** `test_review/keypad_other_screens_test.dart`. V existujúcich testoch odporúčam nahradiť
  `enterText` pomocnou funkciou `typeOnKeypad(tester, '12')`, ktorá posiela klávesy s odstupom 150 ms.

### T8 — Kontrola „odmietnutie má hlásenie“ (nízka, overené z kódu)

- **Kde:** `operator_monkey_test.dart:278-281`.
- **Čo je zle:** `find.byKey('work.message')` nájde aj zelené (`ok`) a oranžové (`warn`) hlásenie, pretože všetky
  bannery majú ten istý kľúč (`work_steps.dart:129`). Kontrola neoveruje, či ide o chybu a či text zodpovedá
  odmietnutiu.
- **Návrh:** dať chybovému banneru vlastný kľúč (`work.error`), alebo v teste porovnať text s `message` poslednej
  odpovede 4xx (falošný server si ju môže pamätať v `lastRefusal`).

### T9 — Stále tie isté semienka (nízka)

- **Kde:** `operator_monkey_test.dart:265` (`seed = 1..seeds`).
- **Čo je zle:** Každá verzia prechádza presne tými istými 1 000 postupnosťami. Nová chyba v zriedkavom stave sa nájde
  len vtedy, ak ho náhodou trafí jedno z týchto semienok.
- **Návrh:** `MONKEY_SEED_BASE` (v bráne napríklad z hashu commitu) a k tomu zoznam „regresných“ semienok, ktoré niekedy
  zlyhali.

## 3. Vernosť simulácie

### T1 — Testy nebežia na Zebre (kritická, overené)

- **Kde:** `app/test/flutter_test_config.dart:10-11`. Všetky testy bežia na **412×1600 dp**. Kompaktné rozloženie
  sa zapne pri `width < 380` (`stow_theme.dart:115`) a vtedy platí aj obmedzenie písma ×1,15 (`main.dart:119`).
- **Čo z toho plynie:** `operator_mistakes_test`, `busy_feedback_test` a hlavne **všetkých 1 000 behov simulátora** vidí
  telefónové rozloženie. To má v kroku počtu tlačidlá „Nenašiel som“ a „Neskôr“ a „Nový balík“ ako textové tlačidlo.
  Na Zebre sú „Nenašiel som“ a „Neskôr“ pri počte skryté a „+“ je malé. Obrazovka je vysoká 1600 dp, preto sa nič
  neodroluje mimo dosahu. `zebra_layout_test` kontroluje rozmer Zebry, ale len rozloženie a len 4 kroky, nie správanie.
- **Overenie:** Simulátor s rozmerom Zebry (`ZEBRA=1 flutter test test_review/monkey_review_test.dart`) bez
  skutočných písiem zlyhá v **každom** behu na `RenderFlex overflowed by 17 pixels`. Je to artefakt písma Ahem, nie
  chyba aplikácie, ale ukazuje, že simulátor na rozmere Zebry nikdy nebežal. So skutočnými písmami (ako v
  `zebra_layout_test`) prešlo všetkých 1 000 semienok. Dnešná aplikácia teda na Zebre obstojí, ale brána to
  nestráži: zmena, ktorá rozbije len kompaktné rozloženie (napríklad skryté „Neskôr“ v kroku počtu), by bránou prešla.
- **Navrhnutý test:** spustiť simulátor v bráne dvakrát, raz na telefóne a raz na Zebre pri písme ×1,15:

```dart
// operator_monkey_test.dart
final zebra = Platform.environment['MONKEY_SCREEN'] == 'zebra';
setUpAll(() async { if (zebra) await loadRealFonts(); });    // the _fonts() of zebra_layout_test, shared
testWidgets('careless picker, seed $seed${zebra ? ' (Zebra)' : ''}', (tester) async {
  if (zebra) {
    tester.view.physicalSize = const Size(480, 800);
    tester.view.devicePixelRatio = 1.5;
    tester.platformDispatcher.textScaleFactorTestValue = 1.15;
    addTearDown(tester.view.reset);
    addTearDown(tester.platformDispatcher.clearTextScaleFactorTestValue);
  }
  ...
```

### T2 — Falošný server je ochotnejší ako skutočný (vysoká, overené)

| Čo | Kde | Overenie |
|---|---|---|
| Stráca len odpovede príkazov, nikdy GET | `fake_server.dart:588` | A1 (R2) |
| `pick` s `tag_code` nekontroluje, či nálepka patrí k artiklu úlohy | `fake_server.dart:480-485` | P2: brzdové platničky „z nálepky filtrov“ prijaté |
| `pick_later` pri neexistujúcej úlohe presunie **iný** riadok (`removeAt(i < 0 ? 0 : i)`) a odpovie OK | `fake_server.dart:513-516` | P2b |
| `pick_short`, `close_parcel`, `answer_check` (prechádza cez `default`) nekontrolujú nič | `fake_server.dart:510, 584` | kód |
| `parcel_id` pri `pick` sa nekontroluje (iný doklad, uzavretý balík) | `fake_server.dart:474` | kód |
| „Stratená odpoveď“ je vždy **po** zápise; nikdy sa nestratí požiadavka **pred** zápisom | `fake_server.dart:587-591` | kód |
| Opakované ID kroku vráti uloženú odpoveď aj pri inom príkaze alebo tele | `fake_server.dart:419-420` | kód |
| Latencia je pre všetky volania rovnaká, bez rozptylu a bez timeoutu nad 15 s | `fake_server.dart:308` | kód, R6 |
| Žiadne 500, neplatný JSON, 401 uprostred práce, 429 | celý súbor | R3, R7 |

Návrh: do `FakeServer` doplniť `loseNextGet`, `loseNextRequest` (stratí sa pred zápisom), `failNext(status, body)`,
`expireSessionAfter(n)`, kontrolu `tag_code` (vlastník nálepky z `locations`), kontrolu existencie úlohy a balíka v
`pick_later`, `pick_short`, `close_parcel`, a množinu `acceptedSteps`. Simulátor potom dostane ťahy
`() => server.loseNextGet = true`, `() => server.failNext(500)`, `() => server.latency = Duration(seconds: 16 + rnd.nextInt(5))`.

Najistejšie by bolo občas spustiť ten istý simulátor proti **skutočnému** serveru v teste (Python server s testovacou
databázou, ako `tests/` na serveri), aby sa ochota falošného servera dala merať.

### T4 — `pumpAndSettle` skryje časovanie (vysoká, overené z kódu)

- **Kde:** `operator_monkey_test.dart:71-74` (`settle()` po každom ťahu).
- **Čo je zle:** Kým beží požiadavka, karta „Čakám na server“ sa točí a `pumpAndSettle` preto čaká na odpoveď
  servera. Neopatrný skladník tak koná **len medzi** požiadavkami. Výnimkou je `impatient`, ktorý však:
  - skenuje len **ten istý** kód (`code = place ?? _barcode[sku]`), nikdy iný,
  - ťuká len na `pick.confirm` a stláča Enter, nikdy „Neskôr“, „+“, „Uzavrieť“ ani odpoveď na otázku,
  - beží s latenciou najviac 4 s, nikdy nad timeout 15 s.
- **Navrhnutý ťah:**

```dart
/// The fast picker: scans the place and right away the item (the reader is still asking about the place), or
/// taps another button while a step is on the way.
Future<void> overlap() async {
  server.latency = Duration(milliseconds: const [300, 800, 16000][rnd.nextInt(3)]);
  final first = [() => hub.add(Scan(place, ScanSource.device)), () => tester.tap(find.byKey(const Key('pick.confirm')))];
  final second = [
    () => hub.add(Scan(_barcode[sku] ?? '8580000000001', ScanSource.device)),
    () async { if (has('pick.later')) await tester.tap(find.byKey(const Key('pick.later')), warnIfMissed: false); },
    () async { if (has('pick.new_parcel')) await tester.tap(find.byKey(const Key('pick.new_parcel')), warnIfMissed: false); },
  ];
  await first[rnd.nextInt(first.length)]();
  await tester.pump(Duration(milliseconds: 50 + rnd.nextInt(300)));
  await second[rnd.nextInt(second.length)]();
  await settle();
  server.latency = Duration.zero;
}
```

### T7 — `zebra_layout_test`: písma a rozsah (stredná, overené)

- **Kde:** `zebra_layout_test.dart:53-74` (`_fonts`), `:39-49` (`_whole`).
- **Čo je zle:**
  - Súbor písma, ktorý neexistuje, sa **potichu preskočí** (`if (File(f).existsSync())`). Na Flutter 3.50.3 sa súbory
    volajú `Roboto-Regular.ttf`, test hľadá `roboto-regular.ttf`. Na Linuxe (rozlišuje veľkosť písmen) sa tak Roboto
    nenačíta, meria sa písmom Ahem a 6 testov zlyhá na „cut off“. Po vytvorení odkazov s malými písmenami všetkých 6
    prešlo. Na Windows to funguje náhodou. Opačný prípad (užšie náhradné písmo) by chybu skryl.
  - Pokrýva len 4 kroky vychystávania a menu. Chýba otázka po vychystaní, karta „Čakám na server“, „Skúsiť znova“,
    koniec dokladu, ručné zadanie kódu so softvérovou klávesnicou (`viewInsets`), otočenie a ostatné obrazovky.
    Otázku a „Skúsiť znova“ som overil (P5, P6, prešli), otočenie zlyhá (A8).
  - `_whole` kontroluje len `f.first`.
- **Návrh:**

```dart
Future<void> load(String family, List<String> files) async {
  final missing = [for (final f in files) if (!File(f).existsSync()) f];
  expect(missing, isEmpty, reason: 'fonts not found — the layout would be measured with the test font');
  ...
}
// and look the files up case-insensitively:
String sdkFont(String name) => Directory(sdk).listSync().map((e) => e.path)
    .firstWhere((p) => p.toLowerCase().endsWith('/$name'.toLowerCase()));
```

### Ďalšie rozdiely voči zariadeniu (domnienky)

- **Klávesnica Zebry vs. `sendKeyEvent`.** Test posiela `LogicalKeyboardKey.digit1` so znakom „1“. MC3300x má modré a
  oranžové prepínače (alfa režim, viacnásobné stláčanie pre písmená), funkčné klávesy, spúšť skenera ako kláves a
  „podržanie“ s inou frekvenciou opakovania. Váš záznam ovládania (`uiLog.key`) už ukladá, čo prišlo. Odporúčam z
  pilotu vytiahnuť skutočné postupnosti udalostí a prehrať ich v teste (`KeyEventSimulator` s `platform: 'android'`
  a skutočnými `keyCode`/`scanCode`).
- **Ťuknutia.** `tester.tap` ťuká presne do stredu. Záznam z pilotu obsahuje polohu, posun aj trvanie dotyku. Ťahy
  simulátora by mali ťukať s rozptylom ±15 dp okolo stredu (rukavica) a občas mimo tlačidla. P3 ukazuje, že to má
  zmysel.
- **Softvérová klávesnica.** `tester.testTextInput` nemení `viewInsets`. Na Zebre klávesnica zaberie okolo 250 dp.
  Test, ktorý po ťuku do poľa nastaví `tester.view.viewInsets = FakeViewPadding(bottom: 250 * 1.5)`, by ukázal, či
  „Potvrdiť“ ostane viditeľné.
- **Falošný čas.** Hranica 80 ms v `KeyboardWedge` je v testoch vždy presne dodržaná (A5). Na zariadení nie.

## 4. Ostatné obrazovky — kde simulátor najviac chýba

Poradie podľa rizika (frekvencia × následok chyby × čo dnes chráni):

1. **Inventúra (`count.dart`)** — najvyššia priorita. Počet sa zadáva vždy a naslepo, bez návrhu, ktorý by sa dal
   potvrdiť. Dnes nefunguje klávesnica (A2). Chyba nie je vidno na mieste, prejaví sa až v rozdieloch zásob. Rozdiely
   voči vychystávaniu: režimy `set`/`add`/`recount` (dvojitý sken toho istého artikla **pripočíta**), `from_qty` a
   `count_conflict` pri dvoch čítačkách, otázka „dokončiť neúplné miesto?“. Orákulum: pre každý artikel alebo nálepku
   na mieste platí `qty_counted == fyzický stav`, nič sa nepripočítalo dvakrát a `finish_location` sa poslal raz.
2. **Príjem (`receive.dart`)** — počet sa píše (bez návrhu), je tu „Vrátiť posledný sken“ (`correct_receipt`),
   výber dátumu spotreby (modálne okno, A3 a klávesnica) a nálepky. Orákulum: `qty_received` na riadkoch, žiadny
   dvojitý `receive` pri stratenej odpovedi, „vrátiť“ vráti práve posledný sken.
3. **Zaskladnenie (`putaway.dart`)** — chyba je fyzicky neviditeľná (tovar na zlom mieste). Navrhnuté množstvo sa
   prepisuje, je tu presun celej nálepky (`tag_move`) a cieľ ako miesto alebo nálepka. Orákulum: zásoby podľa miesta
   po behu.
4. **Vrátenie (`returns.dart`)** a **výpožičky (`loans.dart`)** — menší objem, ale pravidlo „poškodené → karanténa“,
   zrušenie dokladu a strata výpožičky (otázka). Stačí menší simulátor s 200 behmi.

Spoločný návrh: z `_Run` spraviť všeobecný „ovládač“ s tromi časťami pre každú obrazovku: (a) čo obrazovka chce
(z `ScanBar.prompt`), (b) zoznam chýb, (c) orákulum nad falošným serverom na konci. Ťahy klávesnice, siete, rukavíc a
netrpezlivosti sú spoločné. Vďaka tomu by A2 našiel simulátor sám.

## 5. Brána (`tools/app_gate.py`)

### G1 — Verzia Flutteru a `pubspec.lock` (vysoká, overené)

- **Kde:** `app_gate.py:24` (`flutter` z `PATH`), `app_gate.py:52-62`.
- **Čo je zle:**
  - Brána nekontroluje verziu Flutteru. Na 3.50.3 `flutter analyze` hlási **48 infos** (zastaraný import
    `package:flutter/material.dart`), takže brána sa zatvorí. Na inom počítači to isté APK prejde. Výsledok brány teda
    závisí od toho, kto ju spustí.
  - `flutter test` urobí `pub get` a pri inom SDK **prepíše `pubspec.lock`** (overené: `characters`, `clock`, `intl`,
    `matcher`, nový `listen`…). Kontrola čistoty stromu (`git status --porcelain -- app`) prebehne **pred** testami,
    takže APK sa postaví zo závislostí, ktoré nie sú v commite, a pečiatka tvrdí opak.
  - Pečiatka neobsahuje verziu Flutteru ani hash `pubspec.lock`.
- **Návrh:**

```python
PINNED = (ROOT / "app" / ".flutter-version").read_text().strip()          # e.g. 3.38.4
ver = json.loads(subprocess.run([FLUTTER, "--version", "--machine"], capture_output=True, text=True).stdout)
if ver["frameworkVersion"] != PINNED:
    sys.exit(f"Flutter {ver['frameworkVersion']} ≠ {PINNED}")
step("pub get", [FLUTTER, "pub", "get", "--enforce-lockfile"])
...
# after the tests, right before the APK:
if git("status", "--porcelain", "--", "app"):
    sys.exit("tests changed app/ (pubspec.lock?) — the APK would not match the commit")
stamp["flutter"] = ver["frameworkVersion"]; stamp["lock_sha256"] = sha256(APP / "pubspec.lock")
```

### G2 — Pečiatka a nahrávanie (stredná, overené z kódu)

- `build/app_gate.json` je obyčajný súbor. `--seeds 1` vyrobí platnú pečiatku s `monkey_seeds: 1` a pravidlo „nahraj
  len APK s týmto hashom“ (README) kontroluje len človek.
- **Návrh:** pri nahrávaní na server kontrolovať `monkey_seeds >= 1000`, `commit` na `main` a SHA-256 APK. Server
  už z `User-Agent` vie, ktorý commit čítačka beží (`Stowmesh/0.1.0+5 (commit)`). Mohol by upozorniť na build, ktorý
  bránou neprešiel. Nahrávať by sa malo len z CI, nie z vývojárskeho počítača.

### G3 — Bez zariadenia (stredná, domnienka)

Brána je čisto `flutter test`. Nič nepreverí DataWedge intent, skutočné `KeyEvent` Zebry, softvérovú klávesnicu,
haptiku, zvuk, otočenie ani výmenu batérie. Odporúčanie: `integration_test` s krátkym scenárom na jednej MC3300x (alebo
na emulátore 480×800 hdpi s `adb shell am broadcast` v úlohe DataWedge). K tomu ručný kontrolný zoznam na 5 minút pred
každým nahratím: sken, klávesnica pri počte, otázka, „Skúsiť znova“ po vypnutí Wi-Fi.

### G4 — Simulátor v bráne (nízka)

Simulátor beží len pre vychystávanie a len na rozmere telefónu (T1), vždy s rovnakými semienkami (T9). V `flutter test`
navyše beží 60 semienok, ktoré sa potom znova spustia v rámci 1 000. Návrh:
`step("simulátor (Zebra)", [FLUTTER, "test", "test/operator_monkey_test.dart"], {"MONKEY_SEEDS": "1000", "MONKEY_SCREEN": "zebra", "MONKEY_SEED_BASE": commit_int})`
a postupne rovnaké kroky pre inventúru a príjem.

Menšie: `flutter test` neskončí chybou pri `skip:`; brána by mala odmietnuť preskočený test
(`flutter test --reporter json` a spočítať `skipped`).

---

## Meranie simulátora

`test_review/monkey_review_test.dart` je kópia `operator_monkey_test.dart` s meraním: pred každým ťahom zapíše stav
obrazovky (balík, miesto, artikel, počet, otázka, „Skúsiť znova“, koniec) a či ťah niečo spravil.

Výsledok 1 000 behov (25 000 ťahov neopatrného skladníka) na telefóne a na Zebre:

- **Prešlo všetkých 1 000 behov na telefóne aj 1 000 na Zebre** (320×533 dp, skutočné písma). Kompaktné rozloženie
  teda simulátor nezhodí. Chýba však v bráne (T1).
- **Rozdelenie stavov, v ktorých neopatrný skladník koná** (telefón; Zebra sa líši o desatiny percenta):

| Stav obrazovky | Ťahov | Podiel |
|---|---:|---:|
| štítok balíka | 18 038 | **72,2 %** |
| štítok balíka + „Skúsiť znova“ | 1 414 | 5,7 % |
| miesto | 2 640 | 10,6 % |
| artikel | 1 578 | 6,3 % |
| počet | 644 | 2,6 % |
| počet + otázka po vychystaní | 298 | 1,2 % |
| počet + „Skúsiť znova“ | 194 | 0,8 % |
| artikel + „Skúsiť znova“ | 86 | 0,3 % |
| miesto + „Skúsiť znova“ | 72 | 0,3 % |
| koniec dokladu | 36 | 0,1 % |

- **Prečo:** Doklad sa otvára v kroku „štítok balíka“. Z neho vedie len sken 18-ciferného kódu (1 ťah z 26) a
  „+“ (nový balík) doň vracia. Pravdepodobnosť, že za 25 ťahov ani raz nepríde sken štítku, je približne
  (25/26)^25 ≈ 37 %. Asi tretina behov teda celý „neopatrný“ úsek strávi tým, že skenuje miesta a artikle namiesto
  štítku. Krok počtu dostane 2,6 % ťahov, otázka po vychystaní 1,2 % a „Skúsiť znova“ mimo štítka 1,4 %, hoci práve tam
  vznikli nálezy z pilotu.
  Otázka „koľko zostalo“, „Nenašiel som“, „Uzavrieť“ a stav „otázka + Skúsiť znova“ nedostanú žiadny.
- 24 % ťahov nič neurobí (ťuk na tlačidlo, ktoré na obrazovke nie je).
- **Návrh:** (a) neopatrný úsek začať v náhodnom stave: s otvoreným balíkom, s naskenovaným miestom alebo artiklom;
  (b) vyberať ťahy váhovo podľa stavu (v kroku balíka zvýšiť váhu skenu štítku, ťuky len na tlačidlá, ktoré sú na
  obrazovke); (c) v bráne vypisovať tabuľku stavov a zlyhať, keď niektorý stav dostane menej ako napríklad 3 % ťahov.

```dart
/// Moves that make sense now, weighted: what the screen shows is pressed more often than what is not there.
List<(int, Future<void> Function())> weighted() => [
  if (prompt == 'Naskenuj štítok balíka') (6, () => scan(nextSscc())),
  for (final k in ['pick.confirm', 'pick.later', 'pick.short', 'pick.new_parcel', 'pick.close_parcel_now',
                   'work.retry', 'ask.yes', 'ask.no'])
    if (enabled(k)) (3, () => tap(k)),
  (1, () => scan(place)), (1, () => scan('A-01-03')), ...                  // the rest as today, weight 1
];
```

**Vychystanie z nálepky iného artikla (T3):** V osobitnom behu s 1 000 semienkami poslalo v **41 behoch** vychystanie
filtra (úloha 8) s nálepkou brzdových platničiek `TG0000000026` (prvé semienka: 29, 55, 65, 91, 163, 225, …).
Falošný server nálepku pri `pick` nekontroluje (P2) a **všetkých 41 behov prešlo**. Skutočný server by takýto krok
odmietol, alebo by v horšom prípade odpísal zásobu z nesprávnej nálepky. Simulátor to nemá ako zistiť.

## Súbory

| Súbor | Obsah |
|---|---|
| `app/test_review/review_helpers.dart` | `openPick` s `Wifi` (strata odpovede GET), `TestClock` (limit nečinnosti), rozmer Zebry |
| `app/test_review/pick_gaps_test.dart` | R1–R10 |
| `app/test_review/keypad_other_screens_test.dart` | A2: klávesnica na inventúre, príjme a zaskladnení |
| `app/test_review/situations_test.dart` | P1–P6 |
| `app/test_review/monkey_review_test.dart` | simulátor s meraním, `ZEBRA=1` pre rozmer Zebry |

Spustenie: `cd app && flutter test test_review/` (červené testy sú nálezy). Simulátor:
`MONKEY_SEEDS=1000 flutter test test_review/monkey_review_test.dart` a
`ZEBRA=1 MONKEY_SEEDS=1000 flutter test test_review/monkey_review_test.dart`.
