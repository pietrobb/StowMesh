# Stowmesh scanner app

Android app for warehouse workers (Flutter). It talks to the Stowmesh server only through the HTTP API (`/v1`).

Works on rugged scanners and on ordinary phones. Every scan goes through one input, whatever its source:

- **Built-in scanner (Zebra DataWedge):** on start the app creates the DataWedge profile `Stowmesh` for itself —
  intent output (action `org.stowmesh.scanner.SCAN`, broadcast) on, keystroke output off. Nothing to set up by hand.
- **Scanner acting as a keyboard** (bluetooth ring/gun scanner, other rugged devices in keyboard mode): the code ends
  with Enter; it is taken even when no field has focus, and also while the quantity field has focus (a fast run of
  keys ending with Enter is a scan, keys typed by hand go into the field).
- **Camera:** the camera button on every scan screen (ML Kit barcode reader through `mobile_scanner`, works offline).
- **By hand:** the keyboard button; a typed item code is reported to the server as manual entry.

## Picking

Pick list → tap an order → scan the parcel label (SSCC, 18 digits) → for each place in the walk order scan the place
(or its tag, which also identifies the item), the item, check the quantity and confirm. "Not found" and "Later" are
on every place. Each step carries its own step id: if the answer is lost (Wi-Fi), "Retry" sends the same step again
and the server writes it only once. A step waiting for a replan (HTTP 202) is replanned and sent again automatically.

## Put away and move

Scan an item on the receiving ramp, or a place to move from → the item or its tag → the target (a place, a tag of
the same item, or a new tag right after its place; the screen suggests where the item already lies) → quantity →
confirm. A whole tag moves in one step.

## Counting

Blind count: open counts in walk order → scan the place → item or tag → quantity (never prefilled). A second entry
of the same item offers "Add" or "Correct to"; an item moved meanwhile is counted again as a whole. Before finishing a
place the app lists items the system has there but not entered yet; without them the place stays not fully counted.

## Receiving

Open receipts → the receiving place (remembered) → scan an item of the receipt → quantity (never prefilled), tag,
FIFO date → confirm. Received over the expected quantity is shown as extra; the last scan can be taken back (wrong
scan only). Closing shows the differences and asks for confirmation.

## Shelf check

Read only. Take the camera over one shelf: every code in the frames is collected (the scanner adds codes too) and
compared with the stock of the place — matches, missing, extra, unknown. A tag counts for the item on it.

## Installing on Zebra scanners

1. Build a signed release APK (below) or take it from the release page.
2. Copy it to the device and open it (allow "install unknown apps" for the file manager), or install it with
   `adb install -r app-release.apk`, or push it through the device management (StageNow, an MDM).
3. Start the app once: it creates the DataWedge profile `Stowmesh` bound to the app. Check in the DataWedge app if
   scans do not arrive: profile `Stowmesh` enabled, *Intent output* on (action `org.stowmesh.scanner.SCAN`,
   delivery *Broadcast intent*), *Keystroke output* off.
4. Connect the device to the server (QR code, see below) and log in.

Updates: install the new APK over the old one; it must be signed with the same key, otherwise Android refuses it.

## Connecting a device

On the server, register the device and print its connection code:

```
python -m stowmesh.api device RF-07 --server https://wms.example.com
```

Use HTTPS: the device token and the PINs travel with every request. An address typed without a scheme means
`https://`. The released app refuses plain `http://` unless the host was allowed when the APK was built (see Build);
when an `http://` address is typed, the connect screen warns about it.

The second line (`stowmesh://connect?server=…&token=…`) is the connection code. Show it as a QR code and scan it
on the first start of the app — or type the server address and the device token by hand. Workers then log in with
their name and PIN (`python -m stowmesh.api pin LOGIN`), or scan their personal card instead of typing the name
(`python -m stowmesh.api badge LOGIN` prints the card code for a barcode) and type only the PIN.

## Build

```
flutter pub get
flutter test
flutter build apk --release
```

Plain HTTP is allowed only for hosts named at build time, e.g. a test server without TLS in a closed network:
`STOWMESH_HTTP_HOSTS=10.0.0.5,wms.local flutter build apk --release` (or `-PstowmeshHttpHosts=…`). `*` allows any
host — only for demo and test builds.

The APK can be installed directly (no app store needed), e.g. through the device management of the scanners.

### Release gate

An APK for warehouse workers is built only through the gate, from the repository root:

```
python -m tools.app_gate                 # pinned Flutter, all tests, 2 × 1000 simulator runs (phone, Zebra), APK
python -m tools.app_gate --no-apk        # the checks only, while developing
python -m tools.app_gate --verify X.apk  # may this APK go to the devices?
```

The gate runs only on the Flutter version in `app/.flutter-version` (CI uses the same), gets the packages exactly
as in `pubspec.lock`, and refuses a skipped test. The tests include `test/operator_mistakes_test.dart` (mistakes
found on real devices, each a scenario that first failed), `test/review_v16_test.dart` (situations from the review
of the tests: lost answers, the keypad on every screen, the Zebra screen), `test/operator_monkey_test.dart` (a
careless picker: random wrong scans, double taps, gloves beside a button, "not found", closing the parcel, Back,
lost answers and reloads, 500 pages, replans, a second action before the first is answered; then a careful picker
who must finish the order — it must never get stuck, throw, or show a refusal without a red message, and at the end
every written pick came from where the goods lie into a parcel of the order, and each question was answered once)
and `test/zebra_layout_test.dart` (every picking step whole on a 480×800 scanner). The simulator starts in a random
step, weights the moves by what the screen shows and prints how its moves fell on the states (parcel, place, item,
quantity, question, Retry); with 100+ seeds a state under 3 % fails the run. It runs 1000 seeds on a phone and 1000
on the Zebra screen; the seeds move with the commit, so every version meets new runs. A mistake a worker finds becomes a new
scenario before it is fixed. The gate builds only from committed `app/`, checks again after the tests that nothing
in `app/` changed, and writes the commit, the Flutter version, the hash of `pubspec.lock` and the SHA-256 of the APK
into `build/app_gate.json`; upload only an APK that passes `--verify`.

### Release signing key

The key is never in git. Create it once and keep it with a backup — updates need the same key:

```
keytool -genkeypair -v -keystore stowmesh-release.jks -keyalg RSA -keysize 4096 -validity 10000 -alias stowmesh
```

Next to it put `key.properties`:

```
storeFile=stowmesh-release.jks
storePassword=…
keyAlias=stowmesh
keyPassword=…
```

The build looks for `key.properties` in `$STOWMESH_KEY_PROPERTIES`, `android/key.properties` and
`~/.stowmesh/key.properties` (first found; `storeFile` is relative to it). Without it the release APK is signed with
the debug key and the build prints a warning — good for tests only.

## Languages

Every text of the app is in `lib/l10n/`, one file per language (`en.dart`, `sk.dart`, …); `lib/l10n/languages.dart`
lists the languages with their own names and plural rules. English is the reference: a text missing in another
language is shown in English. Dialogs and the date picker come from Flutter in the same language.

Languages: English, Czech, German, Spanish, French, Italian, Hungarian, Dutch, Polish, Portuguese, Romanian, Slovak,
Ukrainian. The person picks the language with the globe button at the top of the connect, login and home screens;
after login it is kept on the server (`PUT /v1/auth/me/lang`) and follows the person to every device, before login
it is kept on the device. Without a choice the app follows the language of the device.

Server error messages are shown in the app's language by their error code (`error` in the answer, key `err.<code>`).
`tests/test_error_texts.py` fails when the server can send a code without an English text, and the Flutter tests
then require it in every language. A code newer than the installed app shows a general translated message with the
code; only people working in the server language see the server's own, more detailed message.

To add a language:

1. Copy `lib/l10n/en.dart` to `lib/l10n/<code>.dart` (ISO 639-1 code, e.g. `sv`) and translate the values. Keys and
   `{placeholders}` stay as they are. Count texts (`home.pick.one`, `home.pick.other` …) need one key per plural form
   of the language — `lib/l10n/plural.dart` has the rules (`one`/`few`/`many`/`other`); add a rule there if the
   language needs a new one.
2. Add one line to `languages` in `lib/l10n/languages.dart`.
3. Run `flutter test test/l10n_test.dart` — it checks that every text exists, has the same placeholders and the right
   plural forms, and that Flutter has its dialogs in the language. `test/l10n_screens_test.dart` opens every screen
   in every language on a 360 × 640 reader and fails on any text that does not fit.

Flutter sets the text direction by the language; the screens have not been checked right to left yet (Arabic,
Hebrew).
