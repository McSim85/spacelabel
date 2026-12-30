# Changelog

## [1.2.2](https://github.com/McSim85/spacelabel/compare/v1.2.1...v1.2.2) (2026-12-30)


### Bug Fixes

* **menubar:** resolve pill clicks under the macOS 27 menu bar ([#87](https://github.com/McSim85/spacelabel/issues/87)) ([97ec3fe](https://github.com/McSim85/spacelabel/commit/97ec3fe367cf84d7b809657090d7731038fb04cd))


### Documentation

* describe macOS 27 pill clicks and correct stale CLAUDE.md facts ([#89](https://github.com/McSim85/spacelabel/issues/89)) ([bf8f54b](https://github.com/McSim85/spacelabel/commit/bf8f54b2b76bacd74192212ccfcb70dd411acf7f))

## [1.2.1](https://github.com/McSim85/spacelabel/compare/v1.2.0...v1.2.1) (2026-07-23)


### Bug Fixes

* **agent:** verify click-to-switch and report orphaned-desktop bounces honestly ([#82](https://github.com/McSim85/spacelabel/issues/82)) ([9b88d8e](https://github.com/McSim85/spacelabel/commit/9b88d8e43cf5c88030d5e27fc9d9e3706c9e917f))

## [1.2.0](https://github.com/McSim85/spacelabel/compare/v1.1.2...v1.2.0) (2026-06-26)


### Features

* **agent:** track lifecycle/reload events, show version in menu; doc completion ([#77](https://github.com/McSim85/spacelabel/issues/77)) ([35fb8ef](https://github.com/McSim85/spacelabel/commit/35fb8ef990bc6ff9eaedc8bbf87d4e860688dda9))

## [1.1.2](https://github.com/McSim85/spacelabel/compare/v1.1.1...v1.1.2) (2026-06-25)


### Documentation

* phase 8 — doc cleanup, screenshots, README polish (v1.1.1) ([#73](https://github.com/McSim85/spacelabel/issues/73)) ([ace0cbc](https://github.com/McSim85/spacelabel/commit/ace0cbcd31214767d891448b87066a62061b396c))

## [1.1.1](https://github.com/McSim85/spacelabel/compare/v1.1.0...v1.1.1) (2026-06-25)


### Bug Fixes

* **menubar:** tooltips don't show — hitTest_ was returning nil for disabled pills ([#70](https://github.com/McSim85/spacelabel/issues/70)) ([4d80580](https://github.com/McSim85/spacelabel/commit/4d80580abbd6f6de0ea1fb8c7665939228c0c76d))

## [1.1.0](https://github.com/McSim85/spacelabel/compare/v1.0.0...v1.1.0) (2026-06-25)


### Features

* **menubar:** hover tooltip on pills with full Space name (item AC) ([#67](https://github.com/McSim85/spacelabel/issues/67)) ([82f1c6e](https://github.com/McSim85/spacelabel/commit/82f1c6e33842a21a6f868a0023a3cd0cada1ee2d))

## [1.0.0](https://github.com/McSim85/spacelabel/compare/v0.9.1...v1.0.0) (2026-06-25)


### ⚠ BREAKING CHANGES

* **wallpaper:** the `spacelabel mode wallpaper` command and the `wallpaper.position` / `wallpaper.font_size` config keys are removed. `mode wallpaper` now exits 2 (invalid choice) and `config set wallpaper.*` exits 1 (unknown key). Existing config.json files keep loading cleanly.

### Features

* **wallpaper:** remove experimental wallpaper mode ([#62](https://github.com/McSim85/spacelabel/issues/62)) ([5b9a94a](https://github.com/McSim85/spacelabel/commit/5b9a94af9760829c1af8f5fa092ccaa382e79654))


### Bug Fixes

* **agent:** exit 0 on lock-busy so KeepAlive doesn't loop (item AB) ([#65](https://github.com/McSim85/spacelabel/issues/65)) ([89dd132](https://github.com/McSim85/spacelabel/commit/89dd132bbc4af829d24035e6a1b88eb3c50be697))

## [0.9.1](https://github.com/McSim85/spacelabel/compare/v0.9.0...v0.9.1) (2026-06-25)


### Bug Fixes

* **cli:** prog_name, help markup, status color, NO_COLOR (K+M+N+Y) ([#59](https://github.com/McSim85/spacelabel/issues/59)) ([29a50f3](https://github.com/McSim85/spacelabel/commit/29a50f3e5a0bcebd9bc0838f877ef9dcfedea0a5))
* **prefs+cli:** Overlay column visible in Prefs; hide-unlabeled moved to Row 3; display list shows overlay status ([#58](https://github.com/McSim85/spacelabel/issues/58)) ([96978ce](https://github.com/McSim85/spacelabel/commit/96978ced6bac1211951e81c9ac585243c82c335d))


### Documentation

* **todo:** add item AB — brew upgrade KeepAlive restart loop (fix-brew-upgrade-race) ([#56](https://github.com/McSim85/spacelabel/issues/56)) ([5178990](https://github.com/McSim85/spacelabel/commit/5178990a70c58d6beed791d41d3e00c10bd32b3c))
* **todo:** add item AC — hover tooltip on menu-bar pills (full Space name) ([#60](https://github.com/McSim85/spacelabel/issues/60)) ([ee898bb](https://github.com/McSim85/spacelabel/commit/ee898bbb35f85faca47891aab02cef35b9cc8d43))

## [0.9.0](https://github.com/McSim85/spacelabel/compare/v0.8.3...v0.9.0) (2026-06-25)


### Features

* **menubar:** click-to-switch toggle in dropdown + Preferences (J) ([ffe2051](https://github.com/McSim85/spacelabel/commit/ffe205102c4287303b2d9f36eaebae1154b8087f))


### Bug Fixes

* **prefs:** center+resurface window on active screen; Edit-menu paste; live clear revert (T+U) ([#53](https://github.com/McSim85/spacelabel/issues/53)) ([ffe2051](https://github.com/McSim85/spacelabel/commit/ffe205102c4287303b2d9f36eaebae1154b8087f))

## [0.8.3](https://github.com/McSim85/spacelabel/compare/v0.8.2...v0.8.3) (2026-06-25)


### Bug Fixes

* **overlay:** clear on fullscreen; add per-display toggle + unlabeled suppression ([#51](https://github.com/McSim85/spacelabel/issues/51)) ([4b6271a](https://github.com/McSim85/spacelabel/commit/4b6271a3f80a80b6f9dd8d735f4fee8fd3f2196b))


### Documentation

* **verification:** record live multi-display acceptance results (O/V/X/AA, 0.8.2) ([#49](https://github.com/McSim85/spacelabel/issues/49)) ([2647fc5](https://github.com/McSim85/spacelabel/commit/2647fc576cdaba80f602f7afdfb61c7e25cda687))

## [0.8.2](https://github.com/McSim85/spacelabel/compare/v0.8.1...v0.8.2) (2026-06-24)


### Bug Fixes

* **switching:** correct multi-display ordinal / Desktop-N mapping ([#46](https://github.com/McSim85/spacelabel/issues/46)) ([4c865f3](https://github.com/McSim85/spacelabel/commit/4c865f3c0c5a549114f0dda37fd44d94952fbb73))


### Documentation

* **todo:** add the Phase-6 fix-session prompts to the README index table ([#45](https://github.com/McSim85/spacelabel/issues/45)) ([cbcc09d](https://github.com/McSim85/spacelabel/commit/cbcc09de0866c5a45ff8a29c2edd99bfe6c86f53))
* **todo:** fix sessions DM Max via curlbot when done/blocked (no hook) ([#47](https://github.com/McSim85/spacelabel/issues/47)) ([3c7ccb4](https://github.com/McSim85/spacelabel/commit/3c7ccb48896529af059e57d46a94d1e7ba7893c6))
* **todo:** fold item J (click-to-switch toggle) into fix-prefs-menubar-ux ([#43](https://github.com/McSim85/spacelabel/issues/43)) ([9f0124a](https://github.com/McSim85/spacelabel/commit/9f0124a425566b701bfc779e7e030e68e0ca0063))

## [0.8.1](https://github.com/McSim85/spacelabel/compare/v0.8.0...v0.8.1) (2026-06-24)


### Bug Fixes

* **cask:** passwordless upgrade + preserve login item across upgrades; zap state.json ([#41](https://github.com/McSim85/spacelabel/issues/41)) ([ad151dd](https://github.com/McSim85/spacelabel/commit/ad151dd5c8ed9f0d18df46103f7dfc2608439c06))


### Documentation

* capture stale Accessibility-grant heuristic + Developer-ID durable cure (item E, README) ([#39](https://github.com/McSim85/spacelabel/issues/39)) ([41f7ed2](https://github.com/McSim85/spacelabel/commit/41f7ed2f48bbd95eb5ca6e9900e316c0a3a55b1e))

## [0.8.0](https://github.com/McSim85/spacelabel/compare/v0.7.0...v0.8.0) (2026-06-24)


### Features

* **switching:** detect stale Accessibility grant + targeted guidance ([#37](https://github.com/McSim85/spacelabel/issues/37)) ([0ff9ca7](https://github.com/McSim85/spacelabel/commit/0ff9ca7644248ac58b8d9ad6d75ee0465492f44c))


### Documentation

* Phase-6 verification results + backlog (verdict: PASS) ([#34](https://github.com/McSim85/spacelabel/issues/34)) ([868a7aa](https://github.com/McSim85/spacelabel/commit/868a7aa44f6e64d4bb75375e59273420678e5a33))
* **todo:** split Phase-6 backlog into parallel fix-session prompts ([#36](https://github.com/McSim85/spacelabel/issues/36)) ([7599908](https://github.com/McSim85/spacelabel/commit/7599908155a4882a24a71cc19dc251a76afb3c42))

## [0.7.0](https://github.com/McSim85/spacelabel/compare/v0.6.1...v0.7.0) (2026-06-23)


### Features

* **dist:** signed .app via Homebrew cask (fixes click-to-switch) + Phase-6 follow-ups ([#32](https://github.com/McSim85/spacelabel/issues/32)) ([df12dde](https://github.com/McSim85/spacelabel/commit/df12ddebdc10a350c94e0eace1779a07ae286306))


### Documentation

* **todo:** go pipx-only — defer Homebrew, add uninstall --purge backlog ([#30](https://github.com/McSim85/spacelabel/issues/30)) ([39a8d2c](https://github.com/McSim85/spacelabel/commit/39a8d2c41b766378ac5f06fc393da3666f6460a0))

## [0.6.1](https://github.com/McSim85/spacelabel/compare/v0.6.0...v0.6.1) (2026-06-22)


### Documentation

* **todo:** mark per-display overlay note superseded by per-Space notes ([#29](https://github.com/McSim85/spacelabel/issues/29)) ([e737646](https://github.com/McSim85/spacelabel/commit/e737646d18e009196059160e47a5e74b92d76533))
* **todo:** refresh backlog statuses to match shipped releases ([#27](https://github.com/McSim85/spacelabel/issues/27)) ([2b84ddd](https://github.com/McSim85/spacelabel/commit/2b84ddd4b3d72efa093969569fda450190b868c3))

## [0.6.0](https://github.com/McSim85/spacelabel/compare/v0.5.0...v0.6.0) (2026-06-22)


### Features

* **agent:** live pill/overlay refresh on Space reorder ([#25](https://github.com/McSim85/spacelabel/issues/25)) ([b10b159](https://github.com/McSim85/spacelabel/commit/b10b15934917580bb6f3beb908caca1f51ac4892))

## [0.5.0](https://github.com/McSim85/spacelabel/compare/v0.4.0...v0.5.0) (2026-06-22)


### Features

* **agent:** single rotated log + bounded boot-catch file ([#23](https://github.com/McSim85/spacelabel/issues/23)) ([18784f6](https://github.com/McSim85/spacelabel/commit/18784f6c7a51760fb535700e37020fee2365f79d))

## [0.4.0](https://github.com/McSim85/spacelabel/compare/v0.3.0...v0.4.0) (2026-06-22)


### Features

* **cli:** add shell tab-completion (zsh/bash/fish) ([#21](https://github.com/McSim85/spacelabel/issues/21)) ([fd77f43](https://github.com/McSim85/spacelabel/commit/fd77f43690f765f4f40573ba2078b1566d406a41))

## [0.3.0](https://github.com/McSim85/spacelabel/compare/v0.2.0...v0.3.0) (2026-06-22)


### Features

* **wallpaper:** persist originals across restarts + font size & TTL eviction ([#19](https://github.com/McSim85/spacelabel/issues/19)) ([bf5c808](https://github.com/McSim85/spacelabel/commit/bf5c8084c81592a7b170686b17789da207c8d2a7))

## [0.2.0](https://github.com/McSim85/spacelabel/compare/v0.1.1...v0.2.0) (2026-06-21)


### Features

* **notes:** add per-Space task queue ([#17](https://github.com/McSim85/spacelabel/issues/17)) ([21fe24c](https://github.com/McSim85/spacelabel/commit/21fe24ce0a0f00cb67dca495218118e33fa6d3de))

## [0.1.1](https://github.com/McSim85/spacelabel/compare/v0.1.0...v0.1.1) (2026-06-21)


### Bug Fixes

* **ci:** trigger publish.yml via PAT + workflow_dispatch fallback ([#14](https://github.com/McSim85/spacelabel/issues/14)) ([6e3e081](https://github.com/McSim85/spacelabel/commit/6e3e0818ac1266fec665214f9c2a9c5cb9d956f0))

## 0.1.0 (2026-06-20)


### Features

* **click-to-switch:** opt-in pill-click Space switching via CGEventPost ([#4](https://github.com/McSim85/spacelabel/issues/4)) ([00e92dc](https://github.com/McSim85/spacelabel/commit/00e92dceb940f08b8b5b4a50111fde3f57947359))
* **phase-4:** implement modules, tests, and docs ([#3](https://github.com/McSim85/spacelabel/issues/3)) ([e4b9093](https://github.com/McSim85/spacelabel/commit/e4b9093a5cfe64f6aaac26a442cf029a844686a1))


### Documentation

* **decisions:** note pre-commit installed; defer branch protection + Discussions to go-public ([b4650ea](https://github.com/McSim85/spacelabel/commit/b4650ea23b29119852e11f572e22238fe7e11ad1))
* **decisions:** record Phase 2 layout/packaging decisions and hand-off ([009f176](https://github.com/McSim85/spacelabel/commit/009f1767c332c988a4941f14eaebcf1ca6dd8048))
* **phase-3:** CLI & UI specs + mockup ([39d8da4](https://github.com/McSim85/spacelabel/commit/39d8da445e66c8a5ccf83d6c923a98c28ae53dc9))
* **phase-3:** CLI & UI specs + mockup; configurable HUD position ([5dd2d24](https://github.com/McSim85/spacelabel/commit/5dd2d2400ce0ec43696a41269ed8253889ed5d8c))
* **phase-7:** add repo CLAUDE.md standing brief ([#2](https://github.com/McSim85/spacelabel/issues/2)) ([3e4875c](https://github.com/McSim85/spacelabel/commit/3e4875cf0b1e6f99214d55a826c44dab97a362f4))
