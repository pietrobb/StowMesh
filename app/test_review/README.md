# Overovacie testy ku kontrole 12. 12. 2026

Testy k správe `docs/review/2026-12-12-app-tests-review.md`. Sú mimo `app/test/`, aby nezatvorili bránu:
červený test = nález v aplikácii alebo vo falošnom serveri, ktorý ešte nie je opravený.

```
cd app
flutter test test_review/pick_gaps_test.dart test_review/keypad_other_screens_test.dart test_review/situations_test.dart
MONKEY_SEEDS=1000 flutter test test_review/monkey_review_test.dart          # meranie stavov simulátora
ZEBRA=1 MONKEY_SEEDS=1000 flutter test test_review/monkey_review_test.dart  # simulátor na 320 × 533 dp
```

Stav na commite b3a4330 (Flutter 3.50.3): 18 testov červených (R1–R5, R7–R10, P2, P2b, P3, P4, 5× klávesnica),
4 zelené (R6, P1, P5, P6).

Pri presune do `app/test/` zmeniť importy `../test/…` na lokálne a `flutter_test_config.dart` vynechať (je kópia).
`flutter analyze` tu hlási `invalid_use_of_visible_for_testing_member` len preto, že priečinok nie je `test/`.
