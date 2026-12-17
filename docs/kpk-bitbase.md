# KPK classical draws

King and a single pawn against a king has 196,608 canonical encodings before removing illegal states. Orient the pawn side as White, then reflect files E through H into A through D. The exact win bitbase uses 24 KiB. The classical evaluator returns zero for a valid theoretical draw and leaves its usual score for a win. It does not adjudicate the game, infer mate distance, change the 50-move rule, or change NNUE evaluation.

The generator has no external data dependency. It starts with no proven wins, then walks the finite game graph to a fixed point. The pawn side needs one winning successor; the defender must have only winning successors. A legal pawn capture draws. The boundary outcomes are checkmate, stalemate, and queen or rook promotion, which must avoid immediate capture and stalemate. Cycles that never become forced wins are draws. The generated table has 111,282 canonical win states.

To regenerate after a native `dist` build, on Linux x86-64:

```sh
g++ -O2 -std=c++17 -DSTORM_PLATFORM_LINUX -DSTORM_BUILD_STATIC \
  -IStorm-Lib/src -IStorm-Lib/vendor/spdlog/include \
  Scripts/GenerateKpk.cpp bin/Dist-linux-x86_64/Storm-Lib/libStorm-Lib.a \
  -lpthread -o /tmp/storm-generate-kpk
/tmp/storm-generate-kpk > /tmp/storm-kpk.inc
cmp /tmp/storm-kpk.inc Storm-Lib/src/KpkTable.inc
```

The UCI suite checks opposition with the same board and opposite side to move, the trapped rook pawn, and color reflection. An external Syzygy WDL cross-check can independently compare all 662,704 legal color/board orientations.

## Wrong bishop and rook pawn fortress

The classical evaluator also scores the following four-piece position as a draw:
the attacker has exactly a bishop and one a- or h-pawn, the defender's king
occupies that pawn's promotion corner, and the bishop cannot attack the corner's
square color. It does not apply if the defending king is outside the corner, the
bishop matches the corner color, or either side has extra material. This is an
evaluation score, not a game termination rule.
