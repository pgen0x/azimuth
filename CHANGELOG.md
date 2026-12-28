# Changelog

All notable changes to this project are documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/).

## [2.38.0](https://github.com/pgen0x/azimuth/compare/v2.37.0...v2.38.0) (2026-12-28)


### Features

* **research:** one-shot runner for the pulse momentum band pre-registration ([#402](https://github.com/pgen0x/azimuth/issues/402)) ([2a3540a](https://github.com/pgen0x/azimuth/commit/2a3540ad5f74373a2b22f143b6cb4b0a72d0d0f1))

## [2.37.0](https://github.com/pgen0x/azimuth/compare/v2.36.0...v2.37.0) (2026-12-24)


### Features

* **journal:** record missing entry-time fields on Solana entries ([#401](https://github.com/pgen0x/azimuth/issues/401)) ([66fc32f](https://github.com/pgen0x/azimuth/commit/66fc32f79904e0fb555f23f3fc68be8449eeafa2))
* **research:** pulse entry left-tail study ([#399](https://github.com/pgen0x/azimuth/issues/399)) ([3acccf6](https://github.com/pgen0x/azimuth/commit/3acccf656b563d2968f4e6465ef7bec62ab20078))
* **research:** two-sided DLMM replay vs sol_bidask on pulse entries ([#396](https://github.com/pgen0x/azimuth/issues/396)) ([d70311b](https://github.com/pgen0x/azimuth/commit/d70311b120e3134cce6b24d09291b03d6d41f8dd))


### Bug Fixes

* **monitor:** skip adopting positions whose account is gone on-chain ([#400](https://github.com/pgen0x/azimuth/issues/400)) ([6e45faa](https://github.com/pgen0x/azimuth/commit/6e45faa3d33f64cb11bc9495bad95456a4f7cb74))

## [2.36.0](https://github.com/pgen0x/azimuth/compare/v2.35.0...v2.36.0) (2026-12-10)


### Features

* **doctor:** grouped, width-aware output and fix false FAIL/WARNs ([#392](https://github.com/pgen0x/azimuth/issues/392)) ([faac01d](https://github.com/pgen0x/azimuth/commit/faac01da4ece335471b529e8307dad348c8e22fd))
* **doctor:** status-screen output with header box, icons and per-check facts ([#394](https://github.com/pgen0x/azimuth/issues/394)) ([d0cef58](https://github.com/pgen0x/azimuth/commit/d0cef586a166e87aa4236fd6e2f6431d6478153c))

## [2.35.0](https://github.com/pgen0x/azimuth/compare/v2.34.7...v2.35.0) (2026-12-10)


### Features

* **hermes:** pin the webhook route to generic and document Hermes 1.0 ([#390](https://github.com/pgen0x/azimuth/issues/390)) ([0ddafaa](https://github.com/pgen0x/azimuth/commit/0ddafaaed6b062f1e938daae685e6183c9ee0f91))

## [2.34.7](https://github.com/pgen0x/azimuth/compare/v2.34.6...v2.34.7) (2026-12-10)


### Bug Fixes

* **webhook:** sign V2 (timestamped) alongside legacy V1 for Hermes v1.0.0 ([#388](https://github.com/pgen0x/azimuth/issues/388)) ([ac18588](https://github.com/pgen0x/azimuth/commit/ac1858875627df397963b41b22b676b42c1260b3))

## [2.34.6](https://github.com/pgen0x/azimuth/compare/v2.34.5...v2.34.6) (2026-12-09)


### Bug Fixes

* **redis:** authenticate redis-cli calls run outside the monitor loop ([#386](https://github.com/pgen0x/azimuth/issues/386)) ([f0bee32](https://github.com/pgen0x/azimuth/commit/f0bee320b5a6536e74af22018e42f6e82c898d92))

## [2.34.5](https://github.com/pgen0x/azimuth/compare/v2.34.4...v2.34.5) (2026-12-09)


### Bug Fixes

* **stats:** render the daily scoreboard as a short, valid phone table ([#384](https://github.com/pgen0x/azimuth/issues/384)) ([c227029](https://github.com/pgen0x/azimuth/commit/c227029d39f1b55deca2048ab181d637df9c47d3))

## [2.34.4](https://github.com/pgen0x/azimuth/compare/v2.34.3...v2.34.4) (2026-12-08)


### Bug Fixes

* **tests:** keep test journals out of the checkout's memories/ ([#382](https://github.com/pgen0x/azimuth/issues/382)) ([d9afee7](https://github.com/pgen0x/azimuth/commit/d9afee7d2d506df064d50ef26c7721681c54b6d2))

## [2.34.3](https://github.com/pgen0x/azimuth/compare/v2.34.2...v2.34.3) (2026-12-08)


### Bug Fixes

* **cards:** render every Telegram card as a valid markdown table ([#380](https://github.com/pgen0x/azimuth/issues/380)) ([92cd754](https://github.com/pgen0x/azimuth/commit/92cd754dec82306df3bcd5aa23790eb7b5f60a8b))

## [2.34.2](https://github.com/pgen0x/azimuth/compare/v2.34.1...v2.34.2) (2026-12-08)


### Bug Fixes

* **pipeline:** journal a canonical gate for every candidate drop path ([#377](https://github.com/pgen0x/azimuth/issues/377)) ([a94f866](https://github.com/pgen0x/azimuth/commit/a94f8664dbf8c6370f3358d842f74a1c57aff79e))
* **stats:** judge the thin-liquidity starvation leg on the current run since go-live ([#378](https://github.com/pgen0x/azimuth/issues/378)) ([5da2aae](https://github.com/pgen0x/azimuth/commit/5da2aaef05b5d19e1ec97b4f71ab814005469627))

## [2.34.1](https://github.com/pgen0x/azimuth/compare/v2.34.0...v2.34.1) (2026-12-05)


### Bug Fixes

* **executor:** journal the entry simulation error and stop calling it a wallet refusal ([#375](https://github.com/pgen0x/azimuth/issues/375)) ([2b7f36c](https://github.com/pgen0x/azimuth/commit/2b7f36cadc4718274af948f227cf716568c80ce2))

## [2.34.0](https://github.com/pgen0x/azimuth/compare/v2.33.1...v2.34.0) (2026-12-05)


### Features

* **pipeline:** relax the pulse h6 downtrend bar behind PULSE_MAX_ENTRY_H6_DROP_PCT with a kill rule ([#372](https://github.com/pgen0x/azimuth/issues/372)) ([669f28d](https://github.com/pgen0x/azimuth/commit/669f28d81087f0ed311d2cdf72096ca4e2ae0fa5))


### Bug Fixes

* **tests:** update two stale source-anchored tests and run every Python test in CI ([#374](https://github.com/pgen0x/azimuth/issues/374)) ([3d8a65b](https://github.com/pgen0x/azimuth/commit/3d8a65bdc824b918147904c80dc12eb4fead8cbb))

## [2.33.1](https://github.com/pgen0x/azimuth/compare/v2.33.0...v2.33.1) (2026-12-05)


### Bug Fixes

* **ai-turns:** label gate rejects with the canonical gate id, no values in the slug ([#370](https://github.com/pgen0x/azimuth/issues/370)) ([648bdbf](https://github.com/pgen0x/azimuth/commit/648bdbfb2b4fe76ce5bcaa72420c748ba5d0a2e0))

## [2.33.0](https://github.com/pgen0x/azimuth/compare/v2.32.0...v2.33.0) (2026-12-04)


### Features

* **monitor:** add P1 pulse exit profile behind PULSE_EXIT_PROFILE with kill rule ([#367](https://github.com/pgen0x/azimuth/issues/367)) ([d0edf89](https://github.com/pgen0x/azimuth/commit/d0edf894943def5bf6ba869bc3d60d72e1197065))


### Bug Fixes

* **stats:** count pre-P1 pulse closes as legacy and show unreconciled p1 closes ([#369](https://github.com/pgen0x/azimuth/issues/369)) ([c73116e](https://github.com/pgen0x/azimuth/commit/c73116e8650d08cb0cf19148483308b87562554c))

## [2.32.0](https://github.com/pgen0x/azimuth/compare/v2.31.0...v2.32.0) (2026-12-04)


### Features

* **pipeline:** relax pulse conviction floor, PvP conflict and h1 gates with kill rules ([#365](https://github.com/pgen0x/azimuth/issues/365)) ([a262d07](https://github.com/pgen0x/azimuth/commit/a262d0745f1e47888d3181b2eea43b32722b83e9))

## [2.31.0](https://github.com/pgen0x/azimuth/compare/v2.30.1...v2.31.0) (2026-12-04)


### Features

* **pipeline:** refuse pulse entries on known thin live liquidity with a kill rule ([#363](https://github.com/pgen0x/azimuth/issues/363)) ([ac50d0d](https://github.com/pgen0x/azimuth/commit/ac50d0dd8d9351aa4f61897a8438ff8d80ea0802))

## [2.30.1](https://github.com/pgen0x/azimuth/compare/v2.30.0...v2.30.1) (2026-12-02)


### Bug Fixes

* **pipeline:** bind the daemon's ticket cap on agent-run entries via max_ticket_sol ([#361](https://github.com/pgen0x/azimuth/issues/361)) ([463f9c0](https://github.com/pgen0x/azimuth/commit/463f9c0b6543584455d23d300f60171275110103))

## [2.30.0](https://github.com/pgen0x/azimuth/compare/v2.29.0...v2.30.0) (2026-12-02)


### Features

* **ai-route:** outcome-aware AI health probe routes a faulty agent deterministic for 2h ([#360](https://github.com/pgen0x/azimuth/issues/360)) ([3003706](https://github.com/pgen0x/azimuth/commit/3003706f34f525db3a767ebe319eb7185ddc2303))
* **pipeline:** upsize pulse tickets 1.4x on deep pools with a kill rule ([#357](https://github.com/pgen0x/azimuth/issues/357)) ([0cdfe18](https://github.com/pgen0x/azimuth/commit/0cdfe18339e02e7955effb2178fd2e48f23e6b50))
* **scanner:** configurable pulse fee/active-TVL bar, default 0.025, with a kill rule ([#358](https://github.com/pgen0x/azimuth/issues/358)) ([fe6d9af](https://github.com/pgen0x/azimuth/commit/fe6d9af5f7b92ceca69bfafbb1de4533b277ff99))

## [2.29.0](https://github.com/pgen0x/azimuth/compare/v2.28.1...v2.29.0) (2026-11-30)


### Features

* **pipeline:** relax the pulse 24h downtrend bar to -50 with a kill rule ([#354](https://github.com/pgen0x/azimuth/issues/354)) ([5fe8be2](https://github.com/pgen0x/azimuth/commit/5fe8be208bdad02de622366851c1a8c4d6da0305))


### Bug Fixes

* **entry:** prune day-long phantom slots and surface seen-store failures ([#356](https://github.com/pgen0x/azimuth/issues/356)) ([19b9bdd](https://github.com/pgen0x/azimuth/commit/19b9bdd453094b0be8ae4166497842bdd64c350b))
* **risk:** confirm peaks and drawdowns on two NAV rows; ignore straddled snapshots ([#353](https://github.com/pgen0x/azimuth/issues/353)) ([4bd8cea](https://github.com/pgen0x/azimuth/commit/4bd8cea299dde4b37952de97fafa58363826ab04))

## [2.28.1](https://github.com/pgen0x/azimuth/compare/v2.28.0...v2.28.1) (2026-11-30)


### Bug Fixes

* **entry:** refuse unreadable deploy reservations and alert on wallet-wide entry blocks ([#351](https://github.com/pgen0x/azimuth/issues/351)) ([c53ca75](https://github.com/pgen0x/azimuth/commit/c53ca7527de50edbfdb9d0e16eb0e01986844cfa))

## [2.28.0](https://github.com/pgen0x/azimuth/compare/v2.27.0...v2.28.0) (2026-11-26)


### Features

* **risk:** evidence pauses clear themselves; drawdown pauses stay manual ([#348](https://github.com/pgen0x/azimuth/issues/348)) ([e2808bb](https://github.com/pgen0x/azimuth/commit/e2808bb322caf3a385ac534671ea8ca85f50b6f7))


### Bug Fixes

* **ai-route:** run gates on the delivered record and stop withholding reject cards ([#350](https://github.com/pgen0x/azimuth/issues/350)) ([956ba03](https://github.com/pgen0x/azimuth/commit/956ba031ada6334aaabd3beee1dcf830aa38b881))
* **alerts:** name the Hermes profile on every send and stop silent failures ([#346](https://github.com/pgen0x/azimuth/issues/346)) ([e910dd7](https://github.com/pgen0x/azimuth/commit/e910dd7e7e1f93c32222612f5ad0e529f5a270b8))
* **pipeline:** require material losses for the pool-cash two-loss streak ([#349](https://github.com/pgen0x/azimuth/issues/349)) ([0532c41](https://github.com/pgen0x/azimuth/commit/0532c41703aa526ce973af755e2ae6b90c2e8dc3))

## [2.27.0](https://github.com/pgen0x/azimuth/compare/v2.26.0...v2.27.0) (2026-11-26)


### Features

* **risk:** wallet drawdown guard that pauses new Solana entries ([#343](https://github.com/pgen0x/azimuth/issues/343)) ([96b074d](https://github.com/pgen0x/azimuth/commit/96b074d8de44e23f10ff7d8a2ecd3486a2ef8df0))


### Bug Fixes

* **settlement:** stop a no-route dust remainder from blocking every entry ([#344](https://github.com/pgen0x/azimuth/issues/344)) ([1494e97](https://github.com/pgen0x/azimuth/commit/1494e9733f5aae0a70808a9444e7df6190a5add8))

## [2.26.0](https://github.com/pgen0x/azimuth/compare/v2.25.0...v2.26.0) (2026-11-25)


### Features

* **research:** add offline S2 smart-inflow evaluator with paired baseline ([#340](https://github.com/pgen0x/azimuth/issues/340)) ([d9f117b](https://github.com/pgen0x/azimuth/commit/d9f117b764cc592b6390b319ef7e7db53176c910))
* **research:** bin-level fee share for the LP majors paper trade ([#342](https://github.com/pgen0x/azimuth/issues/342)) ([7629a4d](https://github.com/pgen0x/azimuth/commit/7629a4d64c0be088c633916d4efd57992baaa159))

## [2.25.0](https://github.com/pgen0x/azimuth/compare/v2.24.0...v2.25.0) (2026-11-24)


### Features

* **scanner:** configurable pulse bot-holder bar with band journal and kill-rule report ([#338](https://github.com/pgen0x/azimuth/issues/338)) ([6242c9d](https://github.com/pgen0x/azimuth/commit/6242c9deab1f491f1d6035bd466f7881ace421bf))

## [2.24.0](https://github.com/pgen0x/azimuth/compare/v2.23.0...v2.24.0) (2026-11-24)


### Features

* **dashboard:** Solana | Robinhood venue switch with a Robinhood calendar ([#334](https://github.com/pgen0x/azimuth/issues/334)) ([f14fccf](https://github.com/pgen0x/azimuth/commit/f14fccf712c5b7210b5a745439c278a9cbc123c2))

## [2.23.0](https://github.com/pgen0x/azimuth/compare/v2.22.0...v2.23.0) (2026-11-20)


### Features

* **research:** add LP majors paper-trader with kill/promote evaluator ([#335](https://github.com/pgen0x/azimuth/issues/335)) ([2c824bb](https://github.com/pgen0x/azimuth/commit/2c824bbbfc13ffb65eff0a1680584c7e7047781d))

## [2.22.0](https://github.com/pgen0x/azimuth/compare/v2.21.0...v2.22.0) (2026-11-19)


### Features

* **dashboard:** month-by-month capital calendar in SOL or USD ([#327](https://github.com/pgen0x/azimuth/issues/327)) ([6d48694](https://github.com/pgen0x/azimuth/commit/6d4869418db27d456c2ac58d986471f739643bb6))

## [2.21.0](https://github.com/pgen0x/azimuth/compare/v2.20.0...v2.21.0) (2026-11-19)


### Features

* **shadow:** journal GMGN smart-money inflow on screened pools ([#329](https://github.com/pgen0x/azimuth/issues/329)) ([f09c8cf](https://github.com/pgen0x/azimuth/commit/f09c8cf93cbdfea5b0d1831900208ee01774bb01))

## [2.20.0](https://github.com/pgen0x/azimuth/compare/v2.19.0...v2.20.0) (2026-11-19)


### Features

* **pipeline:** cap every entry ticket with PULSE_MAX_TICKET_SOL ([#328](https://github.com/pgen0x/azimuth/issues/328)) ([12b2a7d](https://github.com/pgen0x/azimuth/commit/12b2a7db32c62e45f539cb45811690918cba4802))

## [2.19.0](https://github.com/pgen0x/azimuth/compare/v2.18.1...v2.19.0) (2026-11-18)


### Features

* **shadow:** journal fast re-entry after non-loss pulse exits ([#325](https://github.com/pgen0x/azimuth/issues/325)) ([3cf067f](https://github.com/pgen0x/azimuth/commit/3cf067ff5bf20691baae6af35e29c7c37e194041))

## [2.18.1](https://github.com/pgen0x/azimuth/compare/v2.18.0...v2.18.1) (2026-11-16)


### Bug Fixes

* **scanner:** widen the pulse prefilter so the supply shadow can see near misses ([#323](https://github.com/pgen0x/azimuth/issues/323)) ([0b42ad3](https://github.com/pgen0x/azimuth/commit/0b42ad3a5026e07e3ec8e84bfbfda097440273e4))

## [2.18.0](https://github.com/pgen0x/azimuth/compare/v2.17.0...v2.18.0) (2026-11-16)


### Features

* **pipeline:** halve pulse tickets on thin or unknown entry liquidity ([#322](https://github.com/pgen0x/azimuth/issues/322)) ([3d2378c](https://github.com/pgen0x/azimuth/commit/3d2378cf1b3459655976716b3c3f5fe29c4b81be))
* **scanner:** journal pulse fee/active-TVL near misses as supply shadow ([#320](https://github.com/pgen0x/azimuth/issues/320)) ([2ed336a](https://github.com/pgen0x/azimuth/commit/2ed336a9a9969082c01b757579f56af740794c54))

## [2.17.0](https://github.com/pgen0x/azimuth/compare/v2.16.0...v2.17.0) (2026-11-13)


### Features

* **dashboard:** use the Azimuth logo in the header, login page and favicon ([#317](https://github.com/pgen0x/azimuth/issues/317)) ([16850d0](https://github.com/pgen0x/azimuth/commit/16850d056af4a49d2c1add21f63a6033b30bade8))

## [2.16.0](https://github.com/pgen0x/azimuth/compare/v2.15.1...v2.16.0) (2026-11-13)


### Features

* **doctor:** warn when installed Hermes scripts drift from the repo ([#315](https://github.com/pgen0x/azimuth/issues/315)) ([d70f8c7](https://github.com/pgen0x/azimuth/commit/d70f8c72863b8f5ee8876472f17a0352d149022e))
* **monitor:** shadow inventory-share exit for pulse sol_bidask ([#313](https://github.com/pgen0x/azimuth/issues/313)) ([024294a](https://github.com/pgen0x/azimuth/commit/024294a966d4b8bd6fec1bb90d6aa3e344319dfc))
* **pipeline:** journal exit-liquidity-floor live-gate rejects ([#314](https://github.com/pgen0x/azimuth/issues/314)) ([5d1a2ed](https://github.com/pgen0x/azimuth/commit/5d1a2ed2096fdaa34802dc0daef4ff70f84a3c02))
* **realized:** add wallet-cash basis from close and swap proceeds ([#312](https://github.com/pgen0x/azimuth/issues/312)) ([d2c9084](https://github.com/pgen0x/azimuth/commit/d2c90844709d453a9de4fa68ac13d367f3adb4e0))
* **setup:** add env schema and read-only doctor ([#309](https://github.com/pgen0x/azimuth/issues/309)) ([2a357c4](https://github.com/pgen0x/azimuth/commit/2a357c482f540a9bf24035724af59866ce88e948))
* **setup:** azimuth setup wizard (onboarding phase 2) ([#311](https://github.com/pgen0x/azimuth/issues/311)) ([924e0a6](https://github.com/pgen0x/azimuth/commit/924e0a6b99926ae4616cf2fff6282e23579d7c6d))


### Bug Fixes

* **nav:** store unmeasured LP mark as null with a reason, not 0 ([#316](https://github.com/pgen0x/azimuth/issues/316)) ([909c00e](https://github.com/pgen0x/azimuth/commit/909c00e0840caec8e9ac87561fce6a7b10f37654))

## [2.15.1](https://github.com/pgen0x/azimuth/compare/v2.15.0...v2.15.1) (2026-11-09)


### Bug Fixes

* **executor:** bound executor memory and make close journaling crash-safe ([#307](https://github.com/pgen0x/azimuth/issues/307)) ([2f6b401](https://github.com/pgen0x/azimuth/commit/2f6b401c834a01c9b8f62dfa29c62b8075b9d3f3))
* **executor:** cap every Python-spawned node heap and backfill lost closes ([#308](https://github.com/pgen0x/azimuth/issues/308)) ([d13164f](https://github.com/pgen0x/azimuth/commit/d13164fb6cb1f5472e85020210d67fbbc7587b9c))
* **settlement:** stop an unprovable dust proof from halting entries ([#306](https://github.com/pgen0x/azimuth/issues/306)) ([f3bed45](https://github.com/pgen0x/azimuth/commit/f3bed45ea3e6aa7b69e112c0f7dcca1cadaaf51b))
* **systemd:** give price-path 90s and low CPU/IO priority under host pressure ([#305](https://github.com/pgen0x/azimuth/issues/305)) ([d52520a](https://github.com/pgen0x/azimuth/commit/d52520a972493d6df3f610a6d4dcce8cd22c87cb))
* **systemd:** run retention at best-effort IO priority 7, not idle ([#303](https://github.com/pgen0x/azimuth/issues/303)) ([bb79cde](https://github.com/pgen0x/azimuth/commit/bb79cde986d5fab1d7c00132871c0a83640f0e56))

## [2.15.0](https://github.com/pgen0x/azimuth/compare/v2.14.1...v2.15.0) (2026-11-06)


### Features

* **dashboard:** agent brief CLI, /api/agent/brief and ops panel ([#279](https://github.com/pgen0x/azimuth/issues/279)) ([3346dfb](https://github.com/pgen0x/azimuth/commit/3346dfb9fd577c48dfd7871a66f097e6025b1a89))
* **dashboard:** entry funnel panel and brief lines ([#300](https://github.com/pgen0x/azimuth/issues/300)) ([18431bd](https://github.com/pgen0x/azimuth/commit/18431bd244895da93d1ebd1ed9f8cc42ab837acc))
* **dashboard:** growth and experiments panels ([#290](https://github.com/pgen0x/azimuth/issues/290)) ([5dbbc76](https://github.com/pgen0x/azimuth/commit/5dbbc76f5f5183f9b6a107af3d059afa76dabf48))
* **dashboard:** realized-loss operator alerts ([#298](https://github.com/pgen0x/azimuth/issues/298)) ([80ab875](https://github.com/pgen0x/azimuth/commit/80ab875f366783f09247a169a07e6e94525218cf))
* **dashboard:** trace subcommand and brief realized/today panels ([#288](https://github.com/pgen0x/azimuth/issues/288)) ([1e27e3f](https://github.com/pgen0x/azimuth/commit/1e27e3f8c7bb9d038e3ce21c1395387ec4a9f277))
* **dashboard:** unattended operator alerts with dedup ([#292](https://github.com/pgen0x/azimuth/issues/292)) ([68397d6](https://github.com/pgen0x/azimuth/commit/68397d65eb09e9398d044fbf60878d295d9ae27b))
* **entry:** journal score-band sizing evidence on entry and close ([#297](https://github.com/pgen0x/azimuth/issues/297)) ([578daed](https://github.com/pgen0x/azimuth/commit/578daed5140f10580b398eba15398f7b735ca04b))
* **install:** opt-in operator tooling flags and docs for every unit ([#302](https://github.com/pgen0x/azimuth/issues/302)) ([c9adf5b](https://github.com/pgen0x/azimuth/commit/c9adf5b5495c2ef0434a9e667e4a161c05b35d82))
* **rent:** liquidate-legacy-bags operator command ([#287](https://github.com/pgen0x/azimuth/issues/287)) ([e603fa6](https://github.com/pgen0x/azimuth/commit/e603fa621725159a6eaf78d78caf82954ab7b0f2))
* **retention:** gzip-archive old rows of large research journals ([#281](https://github.com/pgen0x/azimuth/issues/281)) ([38c037f](https://github.com/pgen0x/azimuth/commit/38c037fd1cbfa3e630ca2c1d775caeca41a65e95))
* **shadow:** log 0.35 vs 0.40 sol_bidask coverage arms per pulse deploy ([#286](https://github.com/pgen0x/azimuth/issues/286)) ([837dc60](https://github.com/pgen0x/azimuth/commit/837dc6011f2a43c1103b292df18231b5f32828d2))
* **systemd:** optional 6-hourly stale-marker reconcile timer ([#294](https://github.com/pgen0x/azimuth/issues/294)) ([4ecb1c7](https://github.com/pgen0x/azimuth/commit/4ecb1c76ec3540c0546b52f3e052f43ce111dc0e))


### Bug Fixes

* **accounting:** preserve historical cash evidence boundaries ([80b45b1](https://github.com/pgen0x/azimuth/commit/80b45b14b981ebfbf3a4f086d21c40f04674d0a4))
* **accounting:** preserve root cash evidence and historical boundaries ([7289dae](https://github.com/pgen0x/azimuth/commit/7289dae81117846f78647e7c6d293feb0de28be6))
* **dashboard:** trace accepts pair names as symbol lookups ([#289](https://github.com/pgen0x/azimuth/issues/289)) ([c46f926](https://github.com/pgen0x/azimuth/commit/c46f926e5b08ec881529aa97a723401b4827ed45))
* **entry:** copy-safe AI deploy command via --from-pool and --audit ([#283](https://github.com/pgen0x/azimuth/issues/283)) ([d13b076](https://github.com/pgen0x/azimuth/commit/d13b076ed9ef7daa4176519b63bfa039567afed3))
* **entry:** re-anchor once on small active-bin drift instead of refusing ([#285](https://github.com/pgen0x/azimuth/issues/285)) ([7491a1b](https://github.com/pgen0x/azimuth/commit/7491a1bb484ff7cc53fd73a627c305b22fce90f9))
* **markers:** archive stale executor markers with final outcomes ([#293](https://github.com/pgen0x/azimuth/issues/293)) ([aeba4ad](https://github.com/pgen0x/azimuth/commit/aeba4ad36b91cdb250ed7ea83028ef1f1dbb7562))
* **pipeline:** accept unambiguous --from-signal copy slips ([#280](https://github.com/pgen0x/azimuth/issues/280)) ([4229fb8](https://github.com/pgen0x/azimuth/commit/4229fb8428a064241da225e66b242597cb087964))
* **realized:** reconcile closes within minutes, not once a day ([#295](https://github.com/pgen0x/azimuth/issues/295)) ([289d33a](https://github.com/pgen0x/azimuth/commit/289d33a6bfe88a1bd10468a27eb81f4e9b83efec))
* **rent:** pace legacy-bag sales for the keyless Jupiter budget ([#291](https://github.com/pgen0x/azimuth/issues/291)) ([23713c6](https://github.com/pgen0x/azimuth/commit/23713c66e2fac2b13553eb53bbb01f72a401abfc))
* **rent:** report self-resolving reclaim refusals as deferrals, not failures ([#296](https://github.com/pgen0x/azimuth/issues/296)) ([00b2b88](https://github.com/pgen0x/azimuth/commit/00b2b88ec2c37bd04cf37f1e53053aced0fc64f4))
* **rent:** stop dust reclaim from re-quoting the same accounts forever ([#282](https://github.com/pgen0x/azimuth/issues/282)) ([7d4578f](https://github.com/pgen0x/azimuth/commit/7d4578f5bd6cdf8f92255692f57d836d405f0083))


### Performance Improvements

* **dashboard:** cut collector CPU ~7x with fast/slow refresh and single-pass scrub ([#284](https://github.com/pgen0x/azimuth/issues/284)) ([433d69e](https://github.com/pgen0x/azimuth/commit/433d69e788c0944ba13f1f533eb7968ae5b3bbdb))

## [2.14.1](https://github.com/pgen0x/azimuth/compare/v2.14.0...v2.14.1) (2026-11-02)


### Bug Fixes

* **accounting:** isolate temporary quote schedule writes ([9986783](https://github.com/pgen0x/azimuth/commit/9986783a49c5a98b8cc89ecbe6a48de6c6950b4b))
* **accounting:** order NAV quote work by persistent service history ([a6b6eff](https://github.com/pgen0x/azimuth/commit/a6b6eff79e98e351170687114947155c872be3f8))
* **accounting:** preserve fair NAV quote scheduling across account churn ([f66a665](https://github.com/pgen0x/azimuth/commit/f66a665e6b71bbd767c627ef064d0c0942386ef8))
* **accounting:** preserve unrequested accounts in NAV quote rotation ([b4745b9](https://github.com/pgen0x/azimuth/commit/b4745b9cea53f74b50013bdb8c218166d3f73ec9))
* **accounting:** preserve unrequested NAV quote rotation ([4159406](https://github.com/pgen0x/azimuth/commit/41594066777c43b76aca557afe448b219cf91237))
* **accounting:** validate NAV price evidence and distinguish missing marks ([32374df](https://github.com/pgen0x/azimuth/commit/32374df7c2623d34ce02e06a17488ccf5012a218))
* **accounting:** validate spot mark provenance and explain unmeasured NAV ([60fd87d](https://github.com/pgen0x/azimuth/commit/60fd87dbcedcc124354cc35fb151ce474fa693a3))
* **shadow:** keep forecast terminals out of fresh rejection baselines ([922c676](https://github.com/pgen0x/azimuth/commit/922c676a3effa370ce23b2b0878417963bddeb03))
* **shadow:** preserve forecast terminal ownership during bracket selection ([1227357](https://github.com/pgen0x/azimuth/commit/12273578e878953f13162b28d4648e6467f84b0a))

## [2.14.0](https://github.com/pgen0x/azimuth/compare/v2.13.0...v2.14.0) (2026-10-30)


### Features

* **dlmm:** bind existing fee forecasts to entry provenance ([1d267c1](https://github.com/pgen0x/azimuth/commit/1d267c1bc39b279edd4aee2a27a64aadfb3fb5dd))
* **dlmm:** observe discovery candidates before AI routing ([2c348e2](https://github.com/pgen0x/azimuth/commit/2c348e2bff2ec57b48d341c135d2cec5d0732cb6))
* **dlmm:** record pre-sign range check for entry evaluation ([fb40a5d](https://github.com/pgen0x/azimuth/commit/fb40a5d7601d50e13769b9755f49cedef6f7e306))
* **dlmm:** retain bounded PDA history outcomes in entry evidence ([2deeddf](https://github.com/pgen0x/azimuth/commit/2deeddffa909e1f96bbffc66750c1320e6135804))
* **dlmm:** score principal sensitivity alongside forecast fees ([4c95fd7](https://github.com/pgen0x/azimuth/commit/4c95fd700709513ceab14fd3901be8241024db34))
* **dlmm:** verify entry forecasts against source observations and cash ([1750913](https://github.com/pgen0x/azimuth/commit/1750913fcaf73808d6dee00e73af002387ced96a))
* **evaluation:** add paired net exit backtest and quote-only dry run ([4df2c74](https://github.com/pgen0x/azimuth/commit/4df2c748d26cdceace67239f279b9f1c67354d24))
* **research:** collect native candidate price paths in bounded batches ([537c032](https://github.com/pgen0x/azimuth/commit/537c0329d272d2e6db8ec22e04677eff6845a840))
* **research:** enforce finite cash and rent in candidate portfolios ([0066311](https://github.com/pgen0x/azimuth/commit/006631157dff42eff7bf8b7ccdb92913294ab90e))
* **research:** freeze paired price path entry eligibility ([0b29845](https://github.com/pgen0x/azimuth/commit/0b29845a10540ba6877edc3980eeff6ba7ec7190))
* **research:** freeze prospective pool fee tier comparison ([3b399a1](https://github.com/pgen0x/azimuth/commit/3b399a12c018b02f87e62ba11c8f0f1333dddabf))
* **research:** observe independent candidate paper exits with quotes ([64d6283](https://github.com/pgen0x/azimuth/commit/64d6283c07210e6806ac2a403b457a16d773e8ea))
* **research:** replay unfunded candidates across historical periods ([a8ab1e3](https://github.com/pgen0x/azimuth/commit/a8ab1e3438af812d590e33a21f59f113d6e5f58e))
* **research:** restore bounded forecast observations and entry provenance ([7486058](https://github.com/pgen0x/azimuth/commit/748605850417b22d8162dbf9cc67eb8fb377858d))
* **research:** restore optional candidate and net policy research tools ([e323809](https://github.com/pgen0x/azimuth/commit/e323809f8ef6b44d8c7f95f78c535dc5bbbf6321))
* **research:** search frozen net policies before forward dry runs ([b5cf590](https://github.com/pgen0x/azimuth/commit/b5cf590233ccf687d44046632e93b011f5100ef3))
* **research:** stress frozen exits against worse token proceeds ([e1b9151](https://github.com/pgen0x/azimuth/commit/e1b9151f969500c428d483ff930da181ba77a831))
* **research:** validate as-of native price path features ([c41665d](https://github.com/pgen0x/azimuth/commit/c41665d572f7e754b85ad5081d788ff00cafb154))


### Bug Fixes

* **dashboard:** drop the hard-coded 0.35 SOL entry floor from the overview ([67895c6](https://github.com/pgen0x/azimuth/commit/67895c61a6300d5c8a705605d4102acf18eb2ae6))
* **dlmm:** apply conviction risk sizing to AI-selected signals ([910059a](https://github.com/pgen0x/azimuth/commit/910059a0ee8f850182afa3e3c8c5ce9e69c75295))
* **dlmm:** bind prospective fee forecasts to bin attribution ([c20ed46](https://github.com/pgen0x/azimuth/commit/c20ed46493f8368de5cc2cee65f2c314d2e60b29))
* **dlmm:** lower native reserve and retain small-wallet tickets ([9962c37](https://github.com/pgen0x/azimuth/commit/9962c376d5a36adfe5f5f71a828c963ec8ae33cd))
* **dlmm:** port entry eligibility, cash loss gates and production sizing ([3faec69](https://github.com/pgen0x/azimuth/commit/3faec69ba63c85c9a24756a5e2936a5524a58bad))
* **dlmm:** preserve bounded exit bank time series ([1b3a7bc](https://github.com/pgen0x/azimuth/commit/1b3a7bcb06847034744283c64fdceba2ef9688be))
* **dlmm:** record identity for proved pool cash-loss refusals ([08781a1](https://github.com/pgen0x/azimuth/commit/08781a16fcde7a67b2fea06e14338edf3c2890fb))
* **dlmm:** refuse repeat entries into proved cash-negative pools ([1b1e4e4](https://github.com/pgen0x/azimuth/commit/1b1e4e47979a2b11ac4715ec4fae7651caa8be78))
* **dlmm:** refuse SOL ladder entries outside range before signing ([c432172](https://github.com/pgen0x/azimuth/commit/c432172419ad83b99157b0663ab1dbb517328844))
* **dlmm:** reject entry below configured exit liquidity floor ([dd6cd59](https://github.com/pgen0x/azimuth/commit/dd6cd59277f1e7055cf79ecf7d2ce97f60b6e69d))
* **dlmm:** reject inconsistent entry bin anchors ([9cf9e0d](https://github.com/pgen0x/azimuth/commit/9cf9e0dd51d8dbda6f680f8beae306bdf44f56e9))
* **dlmm:** reject ladders below minimum price coverage ([1191ba5](https://github.com/pgen0x/azimuth/commit/1191ba56c603b178439f727fa2e44988ec29bef8))
* **dlmm:** reject non-finite automatic entry scores ([3454875](https://github.com/pgen0x/azimuth/commit/3454875adedacbb60117f328dc12b9c8f2fd6ff9))
* **dlmm:** retain automatic sizing decision provenance ([304077c](https://github.com/pgen0x/azimuth/commit/304077c2131382b2a37fe5b896999760af59ffa6))
* **dlmm:** retain due forecast pools for terminal reads at their frozen range ([2391703](https://github.com/pgen0x/azimuth/commit/2391703604c739fb9889ffa269295d6852e4dcfc))
* **dlmm:** retain fresh forecasts during terminal observations ([b58aa69](https://github.com/pgen0x/azimuth/commit/b58aa6988805c23593e5e9d1a95e2e6bb5e2c75b))
* **dlmm:** retain terminal observations for version two forecasts ([21e74f7](https://github.com/pgen0x/azimuth/commit/21e74f7cf025793131b90b91bcc7df151490e528))
* **entry:** reject two recent proved pool cash losses ([f1a8f0b](https://github.com/pgen0x/azimuth/commit/f1a8f0b9521c0207fe78de56a69a80d5167d2aa5))
* **research:** reject incomplete and nonpositive training cohorts ([f58005a](https://github.com/pgen0x/azimuth/commit/f58005a446d638f639c8fefc26219525db94af9b))
* **shadow:** refresh live baselines after terminal geometry diverges ([ef788f2](https://github.com/pgen0x/azimuth/commit/ef788f2731a308c6e9470f682d816f3d402caccd))
* **shadow:** reuse terminal coverage for falling candidate bins ([4a59f1d](https://github.com/pgen0x/azimuth/commit/4a59f1d3d14f9a03ac20bb341d73b8824bf03950))
* **shadow:** validate terminal history for forecast terminals, not only brackets ([fd396c1](https://github.com/pgen0x/azimuth/commit/fd396c109b173a56f6be6f7dc631eb7169fd2fc8))

## [2.13.0](https://github.com/pgen0x/azimuth/compare/v2.12.0...v2.13.0) (2026-10-30)


### Features

* **dashboard:** redesign with charts, password gate and viewer time zones ([64ea6f6](https://github.com/pgen0x/azimuth/commit/64ea6f6b36df1012c545b9c253ef07601d4ba671))
* **dashboard:** robinhood collector and API route ([959981d](https://github.com/pgen0x/azimuth/commit/959981d3c0afc1d479f3c4048c962992cc46838a))
* **dashboard:** robinhood section in the sidebar ([98faae6](https://github.com/pgen0x/azimuth/commit/98faae668b6b6bc2758be97306e4f4ed836677ff))
* **dashboard:** Robinhood section, shared log sensor and deterministic NAV fixtures ([f098ba6](https://github.com/pgen0x/azimuth/commit/f098ba6ce13edf922ab4376b0bfe9ad6465d746a))
* **dashboard:** sidebar layout, monospace terminal panels, this-bot-only views ([fa736e8](https://github.com/pgen0x/azimuth/commit/fa736e8ad8a073d30649338e7e74ac096bfd05dc))
* **dashboard:** sidebar redesign with charts, password gate and viewer time zones ([77af7cb](https://github.com/pgen0x/azimuth/commit/77af7cbb9252a02c798225fa902c272300ba831b))
* **observe:** rollout gate, idle check and operator runbook ([453643b](https://github.com/pgen0x/azimuth/commit/453643b8c2be3f3d8a6b5811e0fbcc08609efe59))
* **research:** opt-in observe bundle for rejected candidates and shadow exits ([4b286d7](https://github.com/pgen0x/azimuth/commit/4b286d71416bbf7170716cbfbf15088b1431ef5e))
* **research:** opt-in reject identity and bracket reads for rejected candidates ([43a9418](https://github.com/pgen0x/azimuth/commit/43a94182496f18bae51c07b01fd17b90e648cfa1))
* **research:** opt-in shadow exit evaluator with deferred observer writes ([e7af540](https://github.com/pgen0x/azimuth/commit/e7af540f10bae1b24e25c915afb652dfa858120e))


### Bug Fixes

* **accounting:** port production cash-proof and recovered-close accounting ([7176a73](https://github.com/pgen0x/azimuth/commit/7176a73d48121af64292a82fb7340ea273545e70))
* **dashboard:** generic other-bot filter and operator-neutral defaults ([db51c6d](https://github.com/pgen0x/azimuth/commit/db51c6d4ef43690e37b2fdf24738b576f394ba31))
* **dashboard:** keep NAV bridge component ids readable under the shared sensor ([1018079](https://github.com/pgen0x/azimuth/commit/10180791f91291ce9648450a4632d48804d368ee))
* **dashboard:** mask prose wallet phrases without trusting the mask marker ([41ac2b9](https://github.com/pgen0x/azimuth/commit/41ac2b9329fc347b80beae3318921d70c7a635fa))
* **dashboard:** redact credentials across all log panels ([631fa20](https://github.com/pgen0x/azimuth/commit/631fa2004ebaf3e6edbd34748a3370e25d6b7eb2))
* **dashboard:** robinhood review findings ([9c9fa75](https://github.com/pgen0x/azimuth/commit/9c9fa75258b703ed54f9cf820abff99d9aa86135))
* **dlmm:** assess native risk for indexer-omitted positions ([f2b2ae4](https://github.com/pgen0x/azimuth/commit/f2b2ae4e32f5c00f52fae870b51b0cce072d5d55))
* **dlmm:** avoid repeated Hadron routes after confirmed slippage failures ([a5aafcf](https://github.com/pgen0x/azimuth/commit/a5aafcf009e6b5f4947a594cac1745224809151e))
* **dlmm:** back off unusable settlement threshold quotes ([2e36689](https://github.com/pgen0x/azimuth/commit/2e3668990ac786396a61a61b35478c5b535495f6))
* **dlmm:** bind recovery simulation evidence to selected message ([7c08db6](https://github.com/pgen0x/azimuth/commit/7c08db630884e7ce9188afa4a025ddde6faea814))
* **dlmm:** bound discovery waits before tracked risk checks ([e44b3f4](https://github.com/pgen0x/azimuth/commit/e44b3f435066836d9df5360fa0c612f9398c7b5b))
* **dlmm:** bound impact by absolute value for one-lamport recovery ([24eaa19](https://github.com/pgen0x/azimuth/commit/24eaa19d427c4e852698154912130871e85a79a1))
* **dlmm:** carry proved loss bounds into pool entry history ([3047484](https://github.com/pgen0x/azimuth/commit/30474841fda45277f5f7c2fd4457303b329aabcd))
* **dlmm:** deduplicate RPC account reads within one bank context ([9a7a605](https://github.com/pgen0x/azimuth/commit/9a7a605569876dae3b8d7f46d30533f848aab4f8))
* **dlmm:** keep a processed-only failed swap pending until confirmed ([0b34788](https://github.com/pgen0x/azimuth/commit/0b347886f54a9a9d6041e7632f7630e8b26784b0))
* **dlmm:** keep missing exit liquidity unknown ([471bcea](https://github.com/pgen0x/azimuth/commit/471bcea8c1b44d918a04ef7b3154a6b2dc171cd9))
* **dlmm:** keep the young in-range stop-loss grace under native-first valuation ([4459577](https://github.com/pgen0x/azimuth/commit/4459577868abe2be54d524c1938b9ee93b828fe4))
* **dlmm:** keep unavailable fee yield out of low-yield exits ([0a09523](https://github.com/pgen0x/azimuth/commit/0a095237787ae0adb980dd2314891f4e9a5ceede))
* **dlmm:** keep weight refresh off the risk scan path ([bc64c1c](https://github.com/pgen0x/azimuth/commit/bc64c1c8f4711c203abd2818961d35f304d42676))
* **dlmm:** monitor risk-path bundle from production (PR-C) ([0801584](https://github.com/pgen0x/azimuth/commit/0801584c3897e0ef03cfe05e4bbc06b17e782e15))
* **dlmm:** port production executor close and settlement hardening ([71cc362](https://github.com/pgen0x/azimuth/commit/71cc3626e8452305ab569f944caf7c7ff6b5bdce))
* **dlmm:** preserve cooldowns and loss history for unproven LP gains ([c838d9c](https://github.com/pgen0x/azimuth/commit/c838d9cf89099937be86d920f5b7b00d982e683c))
* **dlmm:** preserve lamport precision in position mark records ([0a3e929](https://github.com/pgen0x/azimuth/commit/0a3e9295c85a1830532e6cd742861fea9fbec120))
* **dlmm:** prioritize native risk valuation over indexed fallback ([44a62a6](https://github.com/pgen0x/azimuth/commit/44a62a6f459ea94d4cc10b7cc7ed738cde7fe1ae))
* **dlmm:** recover one-lamport settlements with strict zero-slippage quotes ([87c3cfd](https://github.com/pgen0x/azimuth/commit/87c3cfd2d18811b22cf48ba155bc2f2bd55bc083))
* **dlmm:** reject unmeasured swap price impact ([b14e58b](https://github.com/pgen0x/azimuth/commit/b14e58b6195c4a82996cc314513a1b5ca92177a1))
* **dlmm:** retain close preparation phase timings ([c7fa5af](https://github.com/pgen0x/azimuth/commit/c7fa5af0d8dd797b27cd8f71881e8f65de6f40eb))
* **dlmm:** retain native risk checks during indexer outages ([6b5e98d](https://github.com/pgen0x/azimuth/commit/6b5e98d19180b19eb9129e57a61fda43ec75662d))
* **dlmm:** retain selected swap net recovery evidence ([ea95be9](https://github.com/pgen0x/azimuth/commit/ea95be9125036ecbb6eb6116c8d37f499d57c62f))
* **dlmm:** skip optional market fetch on emergency stop loss ([91d4a60](https://github.com/pgen0x/azimuth/commit/91d4a602e94eb9346f646b7eb23961b894eee4e3))
* **dlmm:** target verified position lookup before close ([700f9c9](https://github.com/pgen0x/azimuth/commit/700f9c9e7b0f51218f49658efd616fac8473065e))
* **dlmm:** wait the base's 30 s for the stop-loss grace fee read ([96e3327](https://github.com/pgen0x/azimuth/commit/96e332726f65d7a9a1ec35d36c3f2bb4de00e316))
* **hermes:** keep unknown fee yield out of the exit-review wake gate ([f77105d](https://github.com/pgen0x/azimuth/commit/f77105df168e66725fa4d9ee085214cdd2b8b737))
* **monitor:** deliver event alerts outside the settlement path ([a6c3dd8](https://github.com/pgen0x/azimuth/commit/a6c3dd890b17bf40ac356cf849c026124a0ebcd0))
* **observe:** configurable gateway unit and neutral runbook wording ([df7f050](https://github.com/pgen0x/azimuth/commit/df7f0509a85536b3a418b445b60e77e6e1a9487c))
* **scanner:** cache AI health probe per poll interval ([c8f249c](https://github.com/pgen0x/azimuth/commit/c8f249cfd262fc81e0f71da2a5afbca7656a3967))
* **scanner:** consume cash history with recovered closes ([43aeb1b](https://github.com/pgen0x/azimuth/commit/43aeb1be5d67814b84a36dfe427aea1dfaaee75d))
* **scanner:** port probe cache and proved pool-memory bounds ([6cefda8](https://github.com/pgen0x/azimuth/commit/6cefda869fb9ff7739dc824b368f15fefec816d4))
* **settlement:** prioritize pending exits over deferred inventory ([33aafd1](https://github.com/pgen0x/azimuth/commit/33aafd15954f66f74a9d4bc2ca312dabbac57fdd))
* **time:** make zone handling configurable instead of hard-coded WIB ([4762d02](https://github.com/pgen0x/azimuth/commit/4762d0211057b4c90f96ff4590d725d382138c19))
* **time:** make zone handling configurable instead of hard-coded WIB ([c4052fd](https://github.com/pgen0x/azimuth/commit/c4052fd023f2e5b4bb8f71adbaa6292307d4c8d2))

## [2.12.0](https://github.com/pgen0x/azimuth/compare/v2.11.0...v2.12.0) (2026-10-29)


### Features

* **dashboard:** add live-change panel for dust and per-mode realized ([b316466](https://github.com/pgen0x/azimuth/commit/b316466a89e20c2ce9a5104702fd16fb58ea4003))
* **dashboard:** add NAV bridge panel for issue 93 ([9da1787](https://github.com/pgen0x/azimuth/commit/9da1787ea736fef06091ef7aaa2012de0759958a))
* **dashboard:** add per-day north-star capital panel ([4a7851b](https://github.com/pgen0x/azimuth/commit/4a7851bd9544c2a39c53ff9796a75fc0b6e62b8f))
* **dashboard:** capital, NAV bridge and live-change views ([bbeb6a4](https://github.com/pgen0x/azimuth/commit/bbeb6a4549d07d2a7bd9eea374c78663b64a16e8))
* **executor:** reclaim rent locked behind settlement dust ([faaac29](https://github.com/pgen0x/azimuth/commit/faaac291c5f59ec24af83cd52fcca99ae7947532))
* **executor:** reclaim rent locked behind settlement dust ([43ce2a0](https://github.com/pgen0x/azimuth/commit/43ce2a096a0e86568e2aa379cbf263014901be54))
* **monitor:** opt-in pulse hold canary on the yield-check grace ([7846e07](https://github.com/pgen0x/azimuth/commit/7846e073de235233b21fef7d3753acdbe8cdfc47))
* **monitor:** opt-in pulse hold canary on the yield-check grace ([a2b9874](https://github.com/pgen0x/azimuth/commit/a2b9874c3c49897180d3835bc22422c71a1b8a07))


### Bug Fixes

* **dashboard:** check NAV ordering where it is read, not by file size ([f8e0fc4](https://github.com/pgen0x/azimuth/commit/f8e0fc4f6dfc972dd75a0704d280562f90f2fab6))
* **dashboard:** label close-journal PnL as a mark ([a76bfc5](https://github.com/pgen0x/azimuth/commit/a76bfc50c1bb701aa2bdbe843697fc986d84247d))
* **dashboard:** ordering-check every row the backward scan reads ([a98dbf5](https://github.com/pgen0x/azimuth/commit/a98dbf5f610f960e6b66c6ba24a2e6a82713a073))
* **dashboard:** preserve unknown accounting and source coverage ([57a9355](https://github.com/pgen0x/azimuth/commit/57a9355a1654271bae1e040c69dba269a7fbed68))
* **executor:** never burn on a no-route quote; measure dust refunds ([723dbd1](https://github.com/pgen0x/azimuth/commit/723dbd1fd4017aa922a3a7f6ad2f8ab8f8494ce5))

## [2.11.0](https://github.com/pgen0x/azimuth/compare/v2.10.0...v2.11.0) (2026-10-14)


### Features

* **dlmm:** archive bounded unsigned exit banks for local replay ([#247](https://github.com/pgen0x/azimuth/issues/247)) ([c1f6b70](https://github.com/pgen0x/azimuth/commit/c1f6b704305dba466cc512ac1a4d90a77d97edfb))
* **dlmm:** freeze candidate fee forecasts in natural shadow cycles ([#238](https://github.com/pgen0x/azimuth/issues/238)) ([59f055c](https://github.com/pgen0x/azimuth/commit/59f055c70b654a45ef58fc93efbd1fca1f8c2837))
* **dlmm:** record bounded canonical liquidity evidence ([#236](https://github.com/pgen0x/azimuth/issues/236)) ([19bf8a5](https://github.com/pgen0x/azimuth/commit/19bf8a54080b1e9fc25958da5c3576f22f0c7b47))
* **evaluation:** assess net SOL profit for every position ([#231](https://github.com/pgen0x/azimuth/issues/231)) ([0cd7ee3](https://github.com/pgen0x/azimuth/commit/0cd7ee3df8335563196738b70c193ea41c5e9bf9))
* **evaluation:** collect pre-entry candidate bin evidence ([cffb7be](https://github.com/pgen0x/azimuth/commit/cffb7bed94042a4fd102768017b129968df37269))
* **evaluation:** preserve executed bin funding costs ([#224](https://github.com/pgen0x/azimuth/issues/224)) ([d617236](https://github.com/pgen0x/azimuth/commit/d617236af99162c6c304fe0e2c209d8d360c522a))
* **evaluation:** quote proved native withdrawal inventory ([#223](https://github.com/pgen0x/azimuth/issues/223)) ([cbb4f7e](https://github.com/pgen0x/azimuth/commit/cbb4f7e835cf9d5e7e81b4b46273ecf1568d9e04))
* **evaluation:** retain native bins around close decisions ([#220](https://github.com/pgen0x/azimuth/issues/220)) ([a15de54](https://github.com/pgen0x/azimuth/commit/a15de5475e99b87d3362bc18159739ae2257e6d8))


### Bug Fixes

* **accounting:** exclude proved expired submissions from rent lifecycle ([#222](https://github.com/pgen0x/azimuth/issues/222)) ([2e5c4c7](https://github.com/pgen0x/azimuth/commit/2e5c4c7af8242cfbf5d03a403f71514cea93f52d))
* **accounting:** retain proved nonpositive native cash labels ([#232](https://github.com/pgen0x/azimuth/issues/232)) ([6c1edd6](https://github.com/pgen0x/azimuth/commit/6c1edd641a0465ef8d0d8916101570db995bc932))
* **accounting:** yield NAV quotes while wallet trades are active ([a3f7bc6](https://github.com/pgen0x/azimuth/commit/a3f7bc6b1b2bae3027fd82ca85bdf3c4a6d3d66c))
* **dlmm:** archive pool oracle for direct exit replay ([b640324](https://github.com/pgen0x/azimuth/commit/b640324e7e768baf7803d12b761541eaba470e99))
* **dlmm:** fan out owned settlement swaps with a shared confirmation deadline ([#241](https://github.com/pgen0x/azimuth/issues/241)) ([219193f](https://github.com/pgen0x/azimuth/commit/219193f56c5acd02e595636776667e818c941b69))
* **dlmm:** include pool oracle in natural exit bank archives ([52ece80](https://github.com/pgen0x/azimuth/commit/52ece8085dee424ae2d16b1e5586ad84e1edcbe1))
* **dlmm:** lower entry liquidity floor to 0.345 SOL ([#242](https://github.com/pgen0x/azimuth/issues/242)) ([2062dac](https://github.com/pgen0x/azimuth/commit/2062dac034de904a525ae04288abe76024afb509))
* **dlmm:** reclaim singleton rent when net refund restores entry liquidity ([#239](https://github.com/pgen0x/azimuth/issues/239)) ([0c9319a](https://github.com/pgen0x/azimuth/commit/0c9319adf20df67538b797f09d4738ffb517ea71))
* **dlmm:** retain PDA history replies during entry build without extending waits ([#240](https://github.com/pgen0x/azimuth/issues/240)) ([267b153](https://github.com/pgen0x/azimuth/commit/267b15392db86b12d33f78ec066932e50a74eb1f))
* **dlmm:** share cash policy in final entry balance check ([#243](https://github.com/pgen0x/azimuth/issues/243)) ([ca91b8d](https://github.com/pgen0x/azimuth/commit/ca91b8dacd8bb69c5d07b20a57131945e922a9ab))
* **dlmm:** skip candidates below the risk-adjusted ticket minimum ([#244](https://github.com/pgen0x/azimuth/issues/244)) ([59f21d0](https://github.com/pgen0x/azimuth/commit/59f21d054e73b715581c70c356c4d0c3b0e7ffdf))
* **dlmm:** verify native inventory for wallet PDA entries ([#245](https://github.com/pgen0x/azimuth/issues/245)) ([ffcdbbd](https://github.com/pgen0x/azimuth/commit/ffcdbbdafd345548f93fdee72db546043fc1d3a9))
* **evaluation:** separate pre-close bin outcomes ([#218](https://github.com/pgen0x/azimuth/issues/218)) ([5699d56](https://github.com/pgen0x/azimuth/commit/5699d567dc09d23fdea98f1c6423c20938c59230))
* **evaluation:** stream daily review journals within memory budget ([745236a](https://github.com/pgen0x/azimuth/commit/745236af2baf00a0feac76f1a33d234560f7a0f9))
* **evaluation:** stream shadow journals within memory budget ([18d2e6f](https://github.com/pgen0x/azimuth/commit/18d2e6f156501fc9dde73cd35724c00f1339bccf))
* **evaluation:** use finalized close time for bin replay ([#219](https://github.com/pgen0x/azimuth/issues/219)) ([559e8a3](https://github.com/pgen0x/azimuth/commit/559e8a3de690d0afca6f05239e57ea8e9443487e))
* **evaluation:** watch live batch candidates before entry gates ([#234](https://github.com/pgen0x/azimuth/issues/234)) ([7764998](https://github.com/pgen0x/azimuth/commit/7764998169876440e166d0aa1edd234edb9a1d4f))
* **executor:** broadcast persisted closes across RPCs concurrently ([#235](https://github.com/pgen0x/azimuth/issues/235)) ([f78bfb2](https://github.com/pgen0x/azimuth/commit/f78bfb237d02a5ea225b7a856e90296d281b19bf))
* **hermes:** bound AI exit review context ([#211](https://github.com/pgen0x/azimuth/issues/211)) ([89070e5](https://github.com/pgen0x/azimuth/commit/89070e50486ca110d8d232571eb5345ac1f6fb5c))
* **settlement:** batch rent refunds when native cash permits ([#233](https://github.com/pgen0x/azimuth/issues/233)) ([456c871](https://github.com/pgen0x/azimuth/commit/456c8715806a77e09c1c439402f78eeeae601a5b))
* **settlement:** refresh expired swap evidence before retry ([bc65df2](https://github.com/pgen0x/azimuth/commit/bc65df2e6ed3a2b038e4da5d2090a7127ae815f9))
* **settlement:** return owned rent during ordinary swaps ([#230](https://github.com/pgen0x/azimuth/issues/230)) ([08cd950](https://github.com/pgen0x/azimuth/commit/08cd95071261b7c7bde2b294673e3476d9a85792))
* **solana:** bound shadow collection phases ([#214](https://github.com/pgen0x/azimuth/issues/214)) ([88db6bc](https://github.com/pgen0x/azimuth/commit/88db6bc937585434d3e46ed488e8de3d9561486d))
* **solana:** bound small settlement slippage by fee cost ([#212](https://github.com/pgen0x/azimuth/issues/212)) ([65c5dce](https://github.com/pgen0x/azimuth/commit/65c5dce47f5c941f48d5863025ce33e93491f677))
* **solana:** confirm signed transactions over HTTP ([#213](https://github.com/pgen0x/azimuth/issues/213)) ([e5b3bd1](https://github.com/pgen0x/azimuth/commit/e5b3bd11330c8be8b2ce8157406a1249fc6a91f3))
* **solana:** include owned inline rent in cash outcomes ([#217](https://github.com/pgen0x/azimuth/issues/217)) ([17b8b91](https://github.com/pgen0x/azimuth/commit/17b8b91686c39af3c1b3e817d0153d92b45eeb39))
* **solana:** preserve risk provenance through timeout adoption ([#210](https://github.com/pgen0x/azimuth/issues/210)) ([78890ca](https://github.com/pgen0x/azimuth/commit/78890ca7c4b20d78541a8575ddc802b9ceeeb529))
* **solana:** probe configured same-endpoint AI fallbacks ([#246](https://github.com/pgen0x/azimuth/issues/246)) ([473e90f](https://github.com/pgen0x/azimuth/commit/473e90f524b3415e617a856d6db67c64d69eb58a))
* **solana:** start emergency settlement at existing retry limit ([#208](https://github.com/pgen0x/azimuth/issues/208)) ([031937c](https://github.com/pgen0x/azimuth/commit/031937c180c1bf77724866427193389587fd8331))
* **solana:** use native marks for ordinary exit risk ([#216](https://github.com/pgen0x/azimuth/issues/216)) ([1a51dda](https://github.com/pgen0x/azimuth/commit/1a51dda7de4c5f1086b9d496ad2873198f93d618))
* **solana:** use native observations for fee pace ([#221](https://github.com/pgen0x/azimuth/issues/221)) ([30e867b](https://github.com/pgen0x/azimuth/commit/30e867b9fa2199732e95c9bc2ec76e58761a440e))
* **solana:** verify suspect PnL against native inventory ([#215](https://github.com/pgen0x/azimuth/issues/215)) ([034aa43](https://github.com/pgen0x/azimuth/commit/034aa4387e2b78301cd918aab2afa43aaee5d272))


### Performance Improvements

* **dlmm:** reduce new position initialization signatures ([#237](https://github.com/pgen0x/azimuth/issues/237)) ([01923d1](https://github.com/pgen0x/azimuth/commit/01923d1a1553cffd1f171a9b6db1123ea408ae1f))

## [2.10.0](https://github.com/pgen0x/azimuth/compare/v2.9.0...v2.10.0) (2026-10-11)


### Features

* **accounting:** bound pool cash across shared rent refunds ([7dd5860](https://github.com/pgen0x/azimuth/commit/7dd5860884c2f9a54582ba83fe5d6e320104f92e))
* **accounting:** bound pool cash across shared rent refunds ([0f4ccf8](https://github.com/pgen0x/azimuth/commit/0f4ccf81a97f9839bc3976e5d08147f87d5af5c5))
* add local operational dashboard for Solana evidence ([#166](https://github.com/pgen0x/azimuth/issues/166)) ([3ba4be0](https://github.com/pgen0x/azimuth/commit/3ba4be0780732c6a49eabdbabc3f2afe197ef7e0))
* **solana:** compare wider ranges in forward shadow study ([b80eb8d](https://github.com/pgen0x/azimuth/commit/b80eb8d4c01583035be0afa158699b59a5058f44))
* **solana:** compare wider ranges in forward shadow study ([68ce3c1](https://github.com/pgen0x/azimuth/commit/68ce3c1440adbd6cb8d0d95beddb5476191477a9))


### Bug Fixes

* accept valid non-tool AI health responses ([72b934c](https://github.com/pgen0x/azimuth/commit/72b934c192dda43563bde5c08acc2b0ba9a63f05))
* **accounting:** pace keyless NAV quotes within rate and time limits ([f585507](https://github.com/pgen0x/azimuth/commit/f585507e3a017d8a1b81afd81572126ecf822d87))
* **accounting:** preserve exact SOL value in cached quotes ([#164](https://github.com/pgen0x/azimuth/issues/164)) ([5a19cfd](https://github.com/pgen0x/azimuth/commit/5a19cfd88915bcff291ed50abcf709a3fe42c72a))
* **accounting:** reconcile rent for reused route accounts ([311e4b5](https://github.com/pgen0x/azimuth/commit/311e4b509da5a7fda23707fcf4b3bd1d4474eb58))
* **accounting:** reconcile rent for reused route accounts ([8535a46](https://github.com/pgen0x/azimuth/commit/8535a46309228596256cbdcbe4305874c004fd60))
* **accounting:** require a valid balance slot for quote marks ([883f6aa](https://github.com/pgen0x/azimuth/commit/883f6aa76550dbde56b236c4409f70cf08009974))
* **accounting:** respect keyless quote rate and snapshot budget ([163fa07](https://github.com/pgen0x/azimuth/commit/163fa078a1f1066ee83899213f5e909d7ea09327))
* **accounting:** validate quote provenance and rotate attempted accounts ([c53b05f](https://github.com/pgen0x/azimuth/commit/c53b05ffe075698160a5ad58caa43ed9b0faea9b))
* **accounting:** validate quote slots and fair bounded rotation ([522bbbd](https://github.com/pgen0x/azimuth/commit/522bbbd32e096a8d9bedbaa99ed0cfbfdc373db5))
* **audit:** distinguish missing evidence from measured token risk ([4111952](https://github.com/pgen0x/azimuth/commit/4111952d67b6d7d8077cac9d9e7d7b3979618eaf))
* **audit:** retain unknown token evidence and measured failures ([0190ec8](https://github.com/pgen0x/azimuth/commit/0190ec8b09944f36fbc7951aa47b4c8587669e23))
* avoid false AI fallback from truncated health probes ([#167](https://github.com/pgen0x/azimuth/issues/167)) ([63b24a2](https://github.com/pgen0x/azimuth/commit/63b24a28fcc96a0c5d8ecf8273b26c63d494b1a5))
* cache fresh Jupiter quote marks ([86f7fbb](https://github.com/pgen0x/azimuth/commit/86f7fbb50b5ae39d2dba3c81545705965e893f5f))
* classify funded LP cohorts and avoid sub-lamport wins ([#168](https://github.com/pgen0x/azimuth/issues/168)) ([e7e75b6](https://github.com/pgen0x/azimuth/commit/e7e75b69d8b5bb98582ddbd1bad7610cca272848))
* **evaluation:** correlate guarded pipeline receipts with AI deliveries ([08856ee](https://github.com/pgen0x/azimuth/commit/08856ee76dc771ce774d759d0c77249073e96025))
* **evaluation:** correlate guarded pipeline receipts with AI deliveries ([39e751a](https://github.com/pgen0x/azimuth/commit/39e751ab602efd0d75792c12dc54286888d71dd9))
* **evaluation:** correlate Hermes multiplex webhook sessions ([#165](https://github.com/pgen0x/azimuth/issues/165)) ([ceed70f](https://github.com/pgen0x/azimuth/commit/ceed70f57bbb3e798e4283d6cd61b8ea7498f769))
* **evaluation:** report root cash after proved rent refunds ([468372d](https://github.com/pgen0x/azimuth/commit/468372d0abe84189b0fa17230bd7db467cdc319b))
* **evaluation:** show root cash after proved rent refunds ([f1035bf](https://github.com/pgen0x/azimuth/commit/f1035bf875b8f5e469ec006afdeb002fdedd7793))
* **hermes:** avoid setup work during DLMM webhook batches ([30713a2](https://github.com/pgen0x/azimuth/commit/30713a2d31848b96c395d8d4b4e84635db2ad73d))
* **hermes:** keep webhook batches out of dependency setup ([bc180fc](https://github.com/pgen0x/azimuth/commit/bc180fc3aba7d359e283ecc523470911fa514ffc))
* **hermes:** require execution receipts for deployment reports ([1143b01](https://github.com/pgen0x/azimuth/commit/1143b0145ecd95ccb55db4e390789ec8c5748167))
* **hermes:** specify absolute command paths and timeout seconds ([5075347](https://github.com/pgen0x/azimuth/commit/5075347efb0cbc0b62f391320bc28aa418e143e3))
* **hermes:** specify absolute command paths and timeout seconds ([523e8d9](https://github.com/pgen0x/azimuth/commit/523e8d9c3a85f9c40f7ea51960f3f8f1acdc27b6))
* **hermes:** verify deployment reports against pipeline receipts ([a4470b7](https://github.com/pgen0x/azimuth/commit/a4470b74c7bb6ba704e55801509093338e2582aa))
* **ops:** honor router account limits across models ([5a744ec](https://github.com/pgen0x/azimuth/commit/5a744ecccef35ff0ea10ec63f49c59e0577a563c))
* **ops:** honor shared router account cooldowns ([dab21db](https://github.com/pgen0x/azimuth/commit/dab21dbe2fa8102542c72a105e1c28e657170671))
* **ops:** preserve provider quota reset deadlines ([9c4b294](https://github.com/pgen0x/azimuth/commit/9c4b29418766179dc51eeddad86b2d059e83a3b2))
* **ops:** stop exhausted quota retries and persist cached resets ([546a1f8](https://github.com/pgen0x/azimuth/commit/546a1f87b04f4bfd969b466a469d0ffd17a938c6))
* **ops:** stop exhausted quota retries and preserve resets ([c10f0f1](https://github.com/pgen0x/azimuth/commit/c10f0f136e7676075e032ba737917b66dcfd844e))
* **pipeline:** apply the learned weight envelope in fallback ranking ([6683cef](https://github.com/pgen0x/azimuth/commit/6683cefd599cbf3c32d80366c4da4f648708e3b1))
* **pipeline:** preserve measured predeploy gate evidence ([20835e0](https://github.com/pgen0x/azimuth/commit/20835e013e8df9d340ebf7ddccc420420ada476c))
* **pipeline:** preserve measured predeploy gate evidence ([660814d](https://github.com/pgen0x/azimuth/commit/660814de3f092bb8ba4c9c1554a2d1c259230ead))
* **pipeline:** read learned weights from the writer envelope ([a0ad422](https://github.com/pgen0x/azimuth/commit/a0ad4229855e8b35409e7bb55b85c0efcaecfe08))
* **pipeline:** share live entry gates before any token swap ([93dd3f0](https://github.com/pgen0x/azimuth/commit/93dd3f0f0df92bb9c7a706112b7e7b797d964fe8))
* **pipeline:** share live entry gates before any token swap ([13387ff](https://github.com/pgen0x/azimuth/commit/13387ff0b4e72f77540ac1c4504f26ae3fb733dc))
* preflight local Hermes webhook before AI route ([26f9b93](https://github.com/pgen0x/azimuth/commit/26f9b937114f0e8e8acc36e854bee28b5d39b594))
* **pulse:** cap bot holder share at 25% ([#201](https://github.com/pgen0x/azimuth/issues/201)) ([43a1121](https://github.com/pgen0x/azimuth/commit/43a1121e9aeb5eb6e60039a18b9d1031754e81e3))
* **report:** label fee TVL timeframe accurately ([#200](https://github.com/pgen0x/azimuth/issues/200)) ([113951f](https://github.com/pgen0x/azimuth/commit/113951f7a5c9020fb0fdf5550a8a49f1ddc76e90))
* **router:** cool definitively retired Gemini models ([3431ff3](https://github.com/pgen0x/azimuth/commit/3431ff3bf68cfe199ce25d837c9800793503d528))
* **router:** cool definitively retired Gemini models ([382c3c7](https://github.com/pgen0x/azimuth/commit/382c3c796711f17a4ab75ffb878fd38388bf0501))
* **router:** cool down exhausted provider budgets across models ([15309c5](https://github.com/pgen0x/azimuth/commit/15309c587f96cd03b712ac88151307b1f116e11c))
* **router:** cool down exhausted provider budgets across models ([b8607ae](https://github.com/pgen0x/azimuth/commit/b8607ae410bf7de09ab936a8ab79e380fda89282))
* **router:** cool down unavailable public and free models ([a6d49b9](https://github.com/pgen0x/azimuth/commit/a6d49b9281021838a5b1607a8ed30f7ff4117834))
* **router:** cool down unavailable public and free models ([9fdc3fc](https://github.com/pgen0x/azimuth/commit/9fdc3fc464cb21c5a88f87c00f3738312767bc6d))
* **router:** fall back on Antigravity retirement notices ([34e3b61](https://github.com/pgen0x/azimuth/commit/34e3b61ec9aadb27168f615042ae982c7afb35ff))
* **router:** fall back on Antigravity retirement notices ([46ec7e1](https://github.com/pgen0x/azimuth/commit/46ec7e1d0751890568aacaf3b921d4b1d4be08ba))
* **router:** honor Gemini daily quota reset per model ([4966e12](https://github.com/pgen0x/azimuth/commit/4966e12acd6ef90de121d7b5650701429609d579))
* **router:** respect Gemini API daily quota reset deadlines ([60c44be](https://github.com/pgen0x/azimuth/commit/60c44bee27c0890c7e993456aa63db443e8f662c))
* **scanner:** log AI probe HTTP status ([51e2662](https://github.com/pgen0x/azimuth/commit/51e266264875009732ad05ae25b867468d50233a))
* **scanner:** log AI probe HTTP status ([58e5f56](https://github.com/pgen0x/azimuth/commit/58e5f56a60e088cd6a3e47db32d11f507a9a0cb9))
* **settlement:** recover rent atomically for residual swaps ([dba5db7](https://github.com/pgen0x/azimuth/commit/dba5db795fc6a05ec32d59c13a48c2c9482a6db0))
* **settlement:** recover rent atomically for uneconomic residual swaps ([5bf571d](https://github.com/pgen0x/azimuth/commit/5bf571dd21a68f46b7ea6ab5fbe6acc92b604bf4))
* **solana:** benchmark SOL-only bin replay against held SOL ([7a07cce](https://github.com/pgen0x/azimuth/commit/7a07cce3f923d7e15c2e13050a966b337639bc48))
* **solana:** benchmark SOL-only bin replay against held SOL ([69a314e](https://github.com/pgen0x/azimuth/commit/69a314e4040c72e6dcd74f67333dc59636f46e36))
* **solana:** exclude unmeasured atomic rent from swap fills ([ee34ba5](https://github.com/pgen0x/azimuth/commit/ee34ba57bad4d3f37d03174d606d82295fde78c4))
* **solana:** exclude unmeasured atomic rent from swap fills ([86d8d55](https://github.com/pgen0x/azimuth/commit/86d8d55dc3501854b9699cfcfb6fb92aa6a61359))
* **solana:** fit NAV quotes within cache freshness ([c8badbe](https://github.com/pgen0x/azimuth/commit/c8badbef8ce48b46abad3118c0676fde3fbeb7ce))
* **solana:** fit NAV quotes within cache freshness ([082235a](https://github.com/pgen0x/azimuth/commit/082235aec3010c04aa76ace051f53f85d1850e8c))
* **solana:** give tied signals equal ranking weight ([ec6f3e5](https://github.com/pgen0x/azimuth/commit/ec6f3e51de63e1679c42b3f988133058beef837e))
* **solana:** give tied signals equal ranking weight ([b2e354a](https://github.com/pgen0x/azimuth/commit/b2e354a254387ee0588df035242a32ac1ba346c8))
* **solana:** learn cash signal weights per entry mode ([0052811](https://github.com/pgen0x/azimuth/commit/0052811e2fdd681ec2ce363daf8bfbc13c822938))
* **solana:** learn cash signal weights per entry mode ([514e6a3](https://github.com/pgen0x/azimuth/commit/514e6a3c00f5a990eedf19a28b8c9cb7a598e050))
* **solana:** learn signal weights from proved cash outcomes ([55eae85](https://github.com/pgen0x/azimuth/commit/55eae85279c6adb4d1860f719bcdc1b65bd813e4))
* **solana:** learn signal weights from proved cash outcomes ([ac0d3df](https://github.com/pgen0x/azimuth/commit/ac0d3df269306b6cb6f94837c938380f511a8864))
* **solana:** preserve legacy balances without stranding fresh lots ([cf61543](https://github.com/pgen0x/azimuth/commit/cf615436e81da5b34ec06cbdfda05332d03d1e24))
* **solana:** preserve legacy tokens during automatic settlement ([4c302ff](https://github.com/pgen0x/azimuth/commit/4c302ffa919f62ba6171fee96885609c56852d4b))
* **solana:** prove fresh settlement lots despite historical residues ([f20112d](https://github.com/pgen0x/azimuth/commit/f20112d56ff1f2ff38d79ad59e778fe9ad04aaec))
* **solana:** reclaim empty hook and pausable route accounts ([4cffb04](https://github.com/pgen0x/azimuth/commit/4cffb04a490b323fffa6415f8d5bb078bffa34e7))
* **solana:** reclaim empty hook and pausable route accounts ([2bf7bff](https://github.com/pgen0x/azimuth/commit/2bf7bff7ea375e3f761ff9cab220f30dbe6d76cb))
* **solana:** reconcile signed transactions after broadcast errors ([f2849f8](https://github.com/pgen0x/azimuth/commit/f2849f828bbbdc5391ea156b01450d74a620fe70))
* **solana:** reconcile signed transactions after broadcast errors ([89bdf28](https://github.com/pgen0x/azimuth/commit/89bdf28e4aefc689d2c32d9678f0c43554429838))
* **solana:** restore position bounds in exit monitor ([b51327a](https://github.com/pgen0x/azimuth/commit/b51327a826ea884cb12ac418888308c124323926))
* **solana:** restore position bounds in exit monitor ([1446996](https://github.com/pgen0x/azimuth/commit/14469960b543256437ef8969d7dd5682049d47ba))
* **solana:** settle only proved position token inventory ([1820819](https://github.com/pgen0x/azimuth/commit/182081957712d4e12ed953523056c6a89c627316))
* **solana:** use finalized blockhash for rent fee checks ([6d2b65c](https://github.com/pgen0x/azimuth/commit/6d2b65c0cb29614fb5850a0e3ae615bc3e120dcb))
* **solana:** use finalized blockhash for rent fee checks ([b994d95](https://github.com/pgen0x/azimuth/commit/b994d95838d77d6d1f5f1d287013a98f7671e2dd))


### Performance Improvements

* **hermes:** consolidate local AI pick context reads ([6d3c270](https://github.com/pgen0x/azimuth/commit/6d3c270bb8af895340519952812937c6cc24242e))
* **hermes:** consolidate local AI pick context reads ([586a379](https://github.com/pgen0x/azimuth/commit/586a37981e16e68ef8cfa4ac55a8e2e5860c703b))
* **hermes:** scope DLMM webhook tools to terminal ([c00bee1](https://github.com/pgen0x/azimuth/commit/c00bee14c9024a0c010a7456311bf324ef8d7676))
* **hermes:** scope DLMM webhook tools to terminal ([13527e7](https://github.com/pgen0x/azimuth/commit/13527e74bc8bb8c7868e4ef425c796be7ec99d65))

## [2.9.0](https://github.com/pgen0x/azimuth/compare/v2.8.0...v2.9.0) (2026-10-05)


### Features

* **accounting:** collect bounded rent account histories ([#143](https://github.com/pgen0x/azimuth/issues/143)) ([ad19477](https://github.com/pgen0x/azimuth/commit/ad19477b9c83dc61e2c08dbf8ec1fde894692964))
* **accounting:** report cash with proven rent refunds ([#144](https://github.com/pgen0x/azimuth/issues/144)) ([4796837](https://github.com/pgen0x/azimuth/commit/479683771034c16dfd18796f3128511b9ab0af10))
* **accounting:** retain exact token account rent evidence ([#140](https://github.com/pgen0x/azimuth/issues/140)) ([8c8e211](https://github.com/pgen0x/azimuth/commit/8c8e211b642a1949ffab52d7d9365277017e9be3))
* **evaluation:** report swap fills and failed fees by slippage ([#160](https://github.com/pgen0x/azimuth/issues/160)) ([69ccf7b](https://github.com/pgen0x/azimuth/commit/69ccf7b2a43ce13d98970717cb59c1914f7f57aa))
* observe liquidation quotes alongside LP marks ([#161](https://github.com/pgen0x/azimuth/issues/161)) ([5b4d317](https://github.com/pgen0x/azimuth/commit/5b4d317f86652d6af4079e7adb8504c39c39b437))
* **solana:** add Helius supplementary NAV valuation ([497cd49](https://github.com/pgen0x/azimuth/commit/497cd491660681ae5da4b19bee527d3a5ceba737))
* **solana:** add Helius supplementary NAV valuation ([d3a6001](https://github.com/pgen0x/azimuth/commit/d3a60013651be8ef1b93e06c03bf6628fffcfaed))
* **solana:** reclaim empty SPL account rent with execution guards ([5d80b17](https://github.com/pgen0x/azimuth/commit/5d80b1725b5baefd3613a9fd144a604b41479181))
* **solana:** safely reclaim empty classic token account rent ([5732dbf](https://github.com/pgen0x/azimuth/commit/5732dbf0b2004359d860a50df2eaa84cc010f889))


### Bug Fixes

* account for program funding via allocate and assign ([dfede39](https://github.com/pgen0x/azimuth/commit/dfede3976e42fffaf8746691249030e4b9788903))
* account for program funding via allocate and assign ([92ec196](https://github.com/pgen0x/azimuth/commit/92ec1964cd6c2ed117e827c54f7e914a4978e473))
* **accounting:** keep incomplete realized values retryable ([#142](https://github.com/pgen0x/azimuth/issues/142)) ([2bc9689](https://github.com/pgen0x/azimuth/commit/2bc9689e56c647b4cc10fb6acf118c7d48350ef8))
* **accounting:** retain swap quotes before broadcast ([#145](https://github.com/pgen0x/azimuth/issues/145)) ([01591f8](https://github.com/pgen0x/azimuth/commit/01591f8e4ed201c82d3dcf6015adf08c5ac59521))
* **ai:** keep zero-position checks from aborting webhook picks ([#150](https://github.com/pgen0x/azimuth/issues/150)) ([09fba24](https://github.com/pgen0x/azimuth/commit/09fba242330fa90290bd0fd95093ee6428c4b62f))
* allow configured AI fallback chain to finish probing ([0621c86](https://github.com/pgen0x/azimuth/commit/0621c86660d280ee4e27c08d97ef72be89fb58c6))
* allow configured AI fallback chain to finish probing ([17094e8](https://github.com/pgen0x/azimuth/commit/17094e8b1d4f52a3b17077ea44ecc148fcf02a03))
* apply configured cleanup floor to both post-close swaps ([640d3bc](https://github.com/pgen0x/azimuth/commit/640d3bc9b00be1a0b988d510aeaa42709da41c40))
* avoid redundant fee transaction before combined close ([#133](https://github.com/pgen0x/azimuth/issues/133)) ([823aec1](https://github.com/pgen0x/azimuth/commit/823aec1e287a9dc00d177d447db4d0938e2a2158))
* classify memo transfers without counting inflows as profit ([bce6491](https://github.com/pgen0x/azimuth/commit/bce64918b751c866def7a0f2d6241757380ed861))
* classify split rent service fees with balance proof ([#127](https://github.com/pgen0x/azimuth/issues/127)) ([9498d3a](https://github.com/pgen0x/azimuth/commit/9498d3aefbc5451db91a602c8db233f0bf8fc57f))
* compare entry yield using scanner timeframe ([#135](https://github.com/pgen0x/azimuth/issues/135)) ([8e6c71d](https://github.com/pgen0x/azimuth/commit/8e6c71dc918e0c821746b7279809b6cc964b878a))
* distinguish expired swaps in execution evaluation ([#162](https://github.com/pgen0x/azimuth/issues/162)) ([6187d28](https://github.com/pgen0x/azimuth/commit/6187d2817a83a6b1102fc1f365bb717dd99b634e))
* durable exits and independent SOL settlement retries ([6726831](https://github.com/pgen0x/azimuth/commit/67268311ec515e16ae555859552db327d8f7fb29))
* estimate swap compute limit instead of reserving maximum ([#134](https://github.com/pgen0x/azimuth/issues/134)) ([9dc647a](https://github.com/pgen0x/azimuth/commit/9dc647a0844255851951cbd5c32265444fd4c5ba))
* expose root settlement cash in evaluation reports ([#132](https://github.com/pgen0x/azimuth/issues/132)) ([e3ec4d4](https://github.com/pgen0x/azimuth/commit/e3ec4d433e18e34e123dd97e79af3d457754cddf))
* gate residual recovery on simulated net SOL proceeds ([#120](https://github.com/pgen0x/azimuth/issues/120)) ([96691db](https://github.com/pgen0x/azimuth/commit/96691dba5de819bd5636c1be97029b5f2bdb6e72))
* **hermes:** persist delivery identity and separate session lifecycle from execution ([#154](https://github.com/pgen0x/azimuth/issues/154)) ([6c5b053](https://github.com/pgen0x/azimuth/commit/6c5b0536a2ad519147940a4cb23e63134aca3064))
* isolate economic settlement retries from risk monitoring ([#124](https://github.com/pgen0x/azimuth/issues/124)) ([873513c](https://github.com/pgen0x/azimuth/commit/873513c4c623a65c9d79a5cc140e4348121e1d95))
* label close-time LP marks as estimates ([cc30f53](https://github.com/pgen0x/azimuth/commit/cc30f530bc151a6ded2704ab9909464c1483dd4c))
* label close-time LP marks as estimates ([e04d90d](https://github.com/pgen0x/azimuth/commit/e04d90de1cc8241159adcfd5cfb3e94f3322337d))
* **learning:** exclude unreconciled and invalid LP outcomes ([#153](https://github.com/pgen0x/azimuth/issues/153)) ([f2925ab](https://github.com/pgen0x/azimuth/commit/f2925ab4d15bdb0b27c46805b9d98b18ae84a22b))
* make costly undated Wallet API estimates opt-in ([bea9eaa](https://github.com/pgen0x/azimuth/commit/bea9eaa22b0662a18dea95240fa29ca91f1f9c7b))
* **monitor:** keep daily reporting off the risk-check loop ([#149](https://github.com/pgen0x/azimuth/issues/149)) ([bfdead5](https://github.com/pgen0x/azimuth/commit/bfdead59f6e3803e423d12e7120759e944682ce6))
* normalize SDK account keys in maintenance classifier ([#129](https://github.com/pgen0x/azimuth/issues/129)) ([6bffbb0](https://github.com/pgen0x/azimuth/commit/6bffbb0352df28da8711fd8e6231a2afc9da63de))
* persist exits and retry unsettled tokens without stalling risk checks ([b817872](https://github.com/pgen0x/azimuth/commit/b817872b6d76248b0dc622afe31e51066bb0c32e))
* prefilter mint and pool cooldowns before AI dispatch ([4e6e2a1](https://github.com/pgen0x/azimuth/commit/4e6e2a17de768651aacb981aab334097b79efbbe))
* prefilter mint and pool cooldowns before AI dispatch ([6c8a308](https://github.com/pgen0x/azimuth/commit/6c8a30814896e5018c42c5294f5c83cc423efaaf))
* preserve exact decimal amounts in token swaps ([#121](https://github.com/pgen0x/azimuth/issues/121)) ([23f7be1](https://github.com/pgen0x/azimuth/commit/23f7be169c600764c6e814cd034f7782042cd1a2))
* preserve native SOL reserve after rent and fees ([#131](https://github.com/pgen0x/azimuth/issues/131)) ([09ebcee](https://github.com/pgen0x/azimuth/commit/09ebcee895ae1e5b973277efc1839ac9a6708e85))
* reclaim empty immutable-owner Token-2022 rent ([#130](https://github.com/pgen0x/azimuth/issues/130)) ([ec99814](https://github.com/pgen0x/azimuth/commit/ec99814c6b235436614d6b0ded89c8513c825e58))
* reconcile memo-bearing native transfers without broad cache refresh ([fd0e2c3](https://github.com/pgen0x/azimuth/commit/fd0e2c394280afdb672f58001a0c80f9dbe90f14))
* reconcile proven Pump cashback and rent maintenance ([#128](https://github.com/pgen0x/azimuth/issues/128)) ([a9128e6](https://github.com/pgen0x/azimuth/commit/a9128e607ce1af86454cd3686f4ba632e9673f30))
* recover live positions when Redis tracking is empty ([#126](https://github.com/pgen0x/azimuth/issues/126)) ([d8428b5](https://github.com/pgen0x/azimuth/commit/d8428b5fdb664e735d19ed29175b8211a620dfab))
* reduce accounting RPC reads and disable automatic Wallet API spend ([5fa9d23](https://github.com/pgen0x/azimuth/commit/5fa9d237d3fad2076d216cb402fb78bb4194b79b))
* report pooled settlement cash without inventing root allocation ([7333bcc](https://github.com/pgen0x/azimuth/commit/7333bcccdda718e3277ac8d6dd390cb9416f62b5))
* report pooled settlement cash without inventing root allocation ([5eb2e05](https://github.com/pgen0x/azimuth/commit/5eb2e055d4f5b2189babd7cb7f943d16aec48ad8))
* **report:** separate reconciled LP outcomes from matched wallet cash ([#148](https://github.com/pgen0x/azimuth/issues/148)) ([eab5cd3](https://github.com/pgen0x/azimuth/commit/eab5cd3fb6da7aaeadde88c2841e7540f0816964))
* require RPC absence before pruning position tracking ([#125](https://github.com/pgen0x/azimuth/issues/125)) ([89520f0](https://github.com/pgen0x/azimuth/commit/89520f004ba29c6a377a96d2765e111f1046c163))
* retry signed deployment bytes across RPC endpoints ([#136](https://github.com/pgen0x/azimuth/issues/136)) ([78e14d2](https://github.com/pgen0x/azimuth/commit/78e14d279d1ae9e0bd75cbc450d6290668904bab))
* retry signed DLMM closes across RPC endpoints ([#122](https://github.com/pgen0x/azimuth/issues/122)) ([c8b93f0](https://github.com/pgen0x/azimuth/commit/c8b93f0f418c080774b66fca5f2cdfb7e63dda44))
* reuse finalized transaction evidence across accounting collectors ([103c763](https://github.com/pgen0x/azimuth/commit/103c763dab6c9c1caa927f2f82f6951ccbc90677))
* **scanner:** resume capacity checks after verified settlement ([#147](https://github.com/pgen0x/azimuth/issues/147)) ([6256526](https://github.com/pgen0x/azimuth/commit/6256526a383cc9ac9fc326edce5a07ffd61162ff))
* **scanner:** use reconciled cash for pool history ([#152](https://github.com/pgen0x/azimuth/issues/152)) ([8772d07](https://github.com/pgen0x/azimuth/commit/8772d079acd66a1d8fe02f6a1557802734ac12a3))
* **shadow:** bound bin sampling to mode horizons ([#146](https://github.com/pgen0x/azimuth/issues/146)) ([c798d04](https://github.com/pgen0x/azimuth/commit/c798d04c7851fc29308ee76f190ea048f531f8e7))
* show native cash separately in evaluation reports ([#119](https://github.com/pgen0x/azimuth/issues/119)) ([92359a6](https://github.com/pgen0x/azimuth/commit/92359a6a8f87b3b32e8166f0774f94e2beb2901c))
* **solana:** accept valid AI health tool arguments and classify failures ([138453b](https://github.com/pgen0x/azimuth/commit/138453b59915dde04457a71a929d81fa3b911df9))
* **solana:** avoid provider rejection of AI probe tool choice ([240b280](https://github.com/pgen0x/azimuth/commit/240b280910fb4fbad56db6c654af78eb4fa817ba))
* **solana:** bound signal dedup after wallet capacity skips ([#138](https://github.com/pgen0x/azimuth/issues/138)) ([38e173c](https://github.com/pgen0x/azimuth/commit/38e173c3bde9e57482da04351482b3c08a94f8b3))
* **solana:** classify fully reconciled rent maintenance ([69bad8c](https://github.com/pgen0x/azimuth/commit/69bad8c3c9de62dac49605029ad4ad503711c339))
* **solana:** classify passive token inflows without counting gifts as profit ([f2403d5](https://github.com/pgen0x/azimuth/commit/f2403d5d4bf7198eebbc6838b752880be050cca1))
* **solana:** enforce turnover stale ticket age exit ([#141](https://github.com/pgen0x/azimuth/issues/141)) ([02fa837](https://github.com/pgen0x/azimuth/commit/02fa8373d6239784b1b9ae9fccba45595752c78d))
* **solana:** exclude unvalued token gifts from evaluation profit ([233e374](https://github.com/pgen0x/azimuth/commit/233e374f7c26d5c7df7a0f2fe4bf8dab7622cd1e))
* **solana:** guard evaluation profit against unvalued token gifts ([85be9f0](https://github.com/pgen0x/azimuth/commit/85be9f09fcbbf893d449e940be0d688718a5c6a2))
* **solana:** isolate passive token inflows from bot accounting ([f284846](https://github.com/pgen0x/azimuth/commit/f28484630f043ff18c0f833b818cbf9be4b32209))
* **solana:** keep defensive exits out of profitable churn ([#137](https://github.com/pgen0x/azimuth/issues/137)) ([7d13f16](https://github.com/pgen0x/azimuth/commit/7d13f16cf10606cc71fae0bac39c8342d7f436b1))
* **solana:** pace NAV quotes and stop on rate limits ([0129715](https://github.com/pgen0x/azimuth/commit/01297153b6babac2c5310c0f4b46c1a2b0ffa1c6))
* **solana:** pace NAV quotes and stop on rate limits ([14ea4af](https://github.com/pgen0x/azimuth/commit/14ea4af75b36ca93fd39094e07ed837f9806f6e3))
* **solana:** pause AI dispatch after measured capacity refusals ([#139](https://github.com/pgen0x/azimuth/issues/139)) ([24c22e5](https://github.com/pgen0x/azimuth/commit/24c22e55a67c82705180ec8490b15959202de7b5))
* **solana:** prefer Hermes AI with deterministic availability fallback ([485809c](https://github.com/pgen0x/azimuth/commit/485809caedaba9bf8b453c552fb8b8a99d3ef125))
* **solana:** prefer Hermes AI with pre-dispatch deterministic fallback ([9abdf82](https://github.com/pgen0x/azimuth/commit/9abdf820f209ab8b3e1ecdf698f4f5eaff306f23))
* **solana:** preserve complete candidate batches in Hermes prompts ([#155](https://github.com/pgen0x/azimuth/issues/155)) ([4a14864](https://github.com/pgen0x/azimuth/commit/4a1486477482cfec95cca0bb73b5adfb1c5e680d))
* **solana:** prevent empty-position cleanup from withdrawing funded liquidity ([#156](https://github.com/pgen0x/azimuth/issues/156)) ([62eac3a](https://github.com/pgen0x/azimuth/commit/62eac3aabbd97d88833d92f9dc57fa5e84105c91))
* **solana:** read finalized version 1 accounting transactions ([#157](https://github.com/pgen0x/azimuth/issues/157)) ([a7d23ea](https://github.com/pgen0x/azimuth/commit/a7d23ea2f58c71a35c2ba316a6987716c27b8435))
* **solana:** read Meteora position maps and nested fees ([d483af2](https://github.com/pgen0x/azimuth/commit/d483af25a594d7e3c5e61455386842ca233d232a))
* **solana:** read Meteora position maps in every executor path ([732b598](https://github.com/pgen0x/azimuth/commit/732b5986d376ec6338d37603520ed4eadca06aa9))
* **solana:** reconcile evaluation blockers and replay actual root decisions ([21a0317](https://github.com/pgen0x/azimuth/commit/21a0317d9ed351368dec2153486e9fc3c3d6755d))
* **solana:** reconcile evaluation blockers and root decision evidence ([c45d035](https://github.com/pgen0x/azimuth/commit/c45d035fe513ea6c39af30d06f79465918ee08e8))
* **solana:** reconcile proven cleanup settlements with closed roots ([5dfec86](https://github.com/pgen0x/azimuth/commit/5dfec86057c59ec18ea30f6ce9f7e52e4b0cdbfb))
* **solana:** reconcile proven cleanup swaps with closed roots ([a7a8541](https://github.com/pgen0x/azimuth/commit/a7a85419612215e852a0ad7431db42691b9dd94d))
* **solana:** reconcile proven external rent maintenance ([8a6c402](https://github.com/pgen0x/azimuth/commit/8a6c4022ce2365c1af2d82ccf3b4ec0b381c9290))
* **solana:** stop false AI availability failures ([d130903](https://github.com/pgen0x/azimuth/commit/d130903f0dcbec0d8f374aeed5d94aca90d05336))
* **solana:** stop RPC failover on rent safety refusal ([#151](https://github.com/pgen0x/azimuth/issues/151)) ([87d4f31](https://github.com/pgen0x/azimuth/commit/87d4f314289591a2e9a3ce53631034ea2e1baadc))
* **solana:** tighten first exit settlement slippage ([#159](https://github.com/pgen0x/azimuth/issues/159)) ([640816e](https://github.com/pgen0x/azimuth/commit/640816e6502defc7511a7026f06160cce748d298))
* **solana:** use compatible required tool choice for AI probe ([3715450](https://github.com/pgen0x/azimuth/commit/3715450fefdada9937050b74513ca392eea9f6bc))
* use configured cleanup floor for post-close residual swaps ([0df26f2](https://github.com/pgen0x/azimuth/commit/0df26f2481524d49b3f10ca35e95cb940d5b8c03))

## [2.8.0](https://github.com/pgen0x/azimuth/compare/v2.7.6...v2.8.0) (2026-09-25)


### Features

* **solana:** add wallet NAV, root cost guard and forward shadow evaluation ([273831b](https://github.com/pgen0x/azimuth/commit/273831b179942de0d39d0752700d72904998b0de))
* **solana:** complete accounting, root cost guard and shadow evaluation paths ([f5cf4bc](https://github.com/pgen0x/azimuth/commit/f5cf4bcd277d2dbb654c4947e8a8578d9ff2d410))
* **solana:** record settlement cash flows and root-chain evidence ([f0f7860](https://github.com/pgen0x/azimuth/commit/f0f786010aca1b17cec458297b42e0bf199d1c36))
* **solana:** record transaction cash flows and root-chain evidence ([e0eb963](https://github.com/pgen0x/azimuth/commit/e0eb963fe117f37402cd5ee89daef4bef3f35c3e))


### Bug Fixes

* **solana:** address 24h audit execution gaps ([b3e2267](https://github.com/pgen0x/azimuth/commit/b3e2267c551c380494e8acd754ac8fe90df13629))
* **solana:** address 24h audit execution gaps ([f8ae238](https://github.com/pgen0x/azimuth/commit/f8ae238e3b997c0a1c58678514eadc86a018abc3))
* **solana:** keep liquidation available during accounting storage failure ([951986c](https://github.com/pgen0x/azimuth/commit/951986cd370e1aa9fe4e0bdac9d1a8ab6b663cb3))
* **solana:** link pre-entry token purchases to the deployed root ([b99129e](https://github.com/pgen0x/azimuth/commit/b99129e16186d9f592a091e1fcbda5463242318c))
* **solana:** preserve explicit roots across monitor reentries ([2ae3c6e](https://github.com/pgen0x/azimuth/commit/2ae3c6e348633b7323f59b12e496ef2f381a4c2d))
* **solana:** reconcile uncertain sends and require active depth ([8a60295](https://github.com/pgen0x/azimuth/commit/8a602955c9d490fe2908c7441cef10b818d55661))
* **solana:** refresh cached facts when attribution schema changes ([80f97c6](https://github.com/pgen0x/azimuth/commit/80f97c67a46db452dfa59be91525731c1b151a63))
* **solana:** require finalized account deletion in root settlement proof ([faa6366](https://github.com/pgen0x/azimuth/commit/faa6366917cecd6b86c6fe5a5f2bdd56b465ab61))
* **solana:** rotate bin sampling fairly and reject undated LP marks ([fe763ce](https://github.com/pgen0x/azimuth/commit/fe763ce1a5876c9c66ff55898aad23a3e0a3f8cd))

## [2.7.6](https://github.com/pgen0x/azimuth/compare/v2.7.5...v2.7.6) (2026-09-21)


### Bug Fixes

* **solana:** make entry routing deterministic ([#91](https://github.com/pgen0x/azimuth/issues/91)) ([05451c8](https://github.com/pgen0x/azimuth/commit/05451c83b5265d4870eb20409a420eaa20ff4007))

## [2.7.5](https://github.com/pgen0x/azimuth/compare/v2.7.4...v2.7.5) (2026-09-21)


### Bug Fixes

* **solana:** tighten LP capital controls ([#88](https://github.com/pgen0x/azimuth/issues/88)) ([ff2694e](https://github.com/pgen0x/azimuth/commit/ff2694e44f621bb926231b0484707ae8781d26dc))

## [2.7.4](https://github.com/pgen0x/azimuth/compare/v2.7.3...v2.7.4) (2026-09-15)


### Bug Fixes

* **solana:** restore Redis-authenticated scanning and safety guards ([#86](https://github.com/pgen0x/azimuth/issues/86)) ([7d04e6f](https://github.com/pgen0x/azimuth/commit/7d04e6fcf5d1124af8dbc066f33086192d32d4bc))

## [2.7.3](https://github.com/pgen0x/azimuth/compare/v2.7.2...v2.7.3) (2026-08-24)


### Bug Fixes

* **solana:** cap dump-swap impact, tighten turnover OOR fuse, risk-scale ticket size ([#84](https://github.com/pgen0x/azimuth/issues/84)) ([c12005d](https://github.com/pgen0x/azimuth/commit/c12005dae186a5cefa30127fd2fd70e1a46f8fc8))

## [2.7.2](https://github.com/pgen0x/azimuth/compare/v2.7.1...v2.7.2) (2026-08-24)


### Bug Fixes

* **indicators:** fetch 1m candles at entry, add Birdeye fallback for GT 429 ([#80](https://github.com/pgen0x/azimuth/issues/80)) ([4521b92](https://github.com/pgen0x/azimuth/commit/4521b9237fcfab4960018a0e108d2b2a1727bc55))

## [2.7.1](https://github.com/pgen0x/azimuth/compare/v2.7.0...v2.7.1) (2026-08-22)


### Bug Fixes

* **scanner:** stop reject-tally reasonKey from erasing the gate name ([6b5efef](https://github.com/pgen0x/azimuth/commit/6b5efef32d173e5157676377b6e976271cc20077))
* **solana:** close turnover stale-ticket hole, kill phantom losses, fix reject tally ([ee40cfd](https://github.com/pgen0x/azimuth/commit/ee40cfd398c4a6de35254df3194f5372074622ed))
* **solana:** stop booking losses that never happened, and cut the drawdown tail earlier ([2566622](https://github.com/pgen0x/azimuth/commit/256662249368d7d7d183de425efc78c0a6750818))
* **solana:** widen suspect-read guard to catch shallower indexing-lag misreads ([06bc9d1](https://github.com/pgen0x/azimuth/commit/06bc9d1b18547130028ca426ca39de5d5d0d1e9b))

## [2.7.0](https://github.com/pgen0x/azimuth/compare/v2.6.3...v2.7.0) (2026-08-17)


### Features

* **solana:** close the turnover stale-ticket hole, and journal what it needs ([26bde90](https://github.com/pgen0x/azimuth/commit/26bde90becadd136a5ddf8bea490aade3b062b1b))
* **solana:** close the turnover stale-ticket hole, and journal what it needs ([7151c73](https://github.com/pgen0x/azimuth/commit/7151c7378976f9e7ebf72334d22619856a487801))


### Bug Fixes

* **robinhood:** bound the repeat-fill cooldown at 24h, not 72h ([3429ea5](https://github.com/pgen0x/azimuth/commit/3429ea51932eeefe6f46bb5c9a5474b10573fd31))
* **robinhood:** bound the repeat-fill cooldown at 24h, not 72h ([a60ecc7](https://github.com/pgen0x/azimuth/commit/a60ecc79f8213bcacb987b023cb80bd38b2fa872))
* **robinhood:** retry an empty gateway leaderboard, and log the funnel ([eac6244](https://github.com/pgen0x/azimuth/commit/eac62449327a0f18e03aab8da36cb299ce0ec8a0))
* **robinhood:** retry an empty gateway leaderboard, and log the funnel ([145aa92](https://github.com/pgen0x/azimuth/commit/145aa92e04708a97007db7b20d2ae6b3bebc43e9))

## [2.6.3](https://github.com/pgen0x/azimuth/compare/v2.6.2...v2.6.3) (2026-08-16)


### Bug Fixes

* **install:** skip non-files when copying the cron pre-run scripts ([1b3bcc9](https://github.com/pgen0x/azimuth/commit/1b3bcc9a139b6b78dec7271ece8f5ecdbc6b024d))

## [2.6.2](https://github.com/pgen0x/azimuth/compare/v2.6.1...v2.6.2) (2026-08-16)


### Bug Fixes

* **solana:** stop a 5m price candle from writing a 30-day ban ([88d5408](https://github.com/pgen0x/azimuth/commit/88d540899f00227c2cebe3b9bcb468306a06f23a))
* **solana:** stop a 5m price candle from writing a 30-day ban ([752b37a](https://github.com/pgen0x/azimuth/commit/752b37ac06071b5a1b1ff6fb465998da8d8bb961))

## [2.6.1](https://github.com/pgen0x/azimuth/compare/v2.6.0...v2.6.1) (2026-08-14)


### Bug Fixes

* **momentum:** read our own pool's price, not a dead pool's ([ad4ad2b](https://github.com/pgen0x/azimuth/commit/ad4ad2b695a59fd339f0cd5f549c1ddc77f2ec77))
* **momentum:** read our own pool's price, not a dead pool's ([a424001](https://github.com/pgen0x/azimuth/commit/a4240017fb1e192c05cf27d4fdc6277c6eb9aba9))

## [2.6.0](https://github.com/pgen0x/azimuth/compare/v2.5.1...v2.6.0) (2026-08-14)


### Features

* **robinhood:** screen the tail of the volume ranking, and stop muting a clean close ([671f317](https://github.com/pgen0x/azimuth/commit/671f3177931e2beb41519931ae1abe867c3b5b8d))
* **robinhood:** screen the tail of the volume ranking, not its head ([d309ac7](https://github.com/pgen0x/azimuth/commit/d309ac7c2d7138240532dc0c7f6298118e1d3d35))


### Bug Fixes

* **solana:** stop paying for depth the market never reaches ([49e2af3](https://github.com/pgen0x/azimuth/commit/49e2af33db0b4d19d1e0471851cab0de8a6c1967))
* **solana:** stop paying for depth the market never reaches ([5d17178](https://github.com/pgen0x/azimuth/commit/5d17178c3c8d16c2b506749871db877b6c065eef))
* **turnover:** stop muting a clean close for two hours ([5f805f4](https://github.com/pgen0x/azimuth/commit/5f805f4fcde77d82f190f5f347eca67c38cec861))
* **turnover:** widen the ranked feed, and stop muting a clean close ([9c0f34a](https://github.com/pgen0x/azimuth/commit/9c0f34a4c5907542dcb3d2ae77176d7ffe7c802c))

## [2.5.1](https://github.com/pgen0x/azimuth/compare/v2.5.0...v2.5.1) (2026-08-13)


### Bug Fixes

* **turnover:** judge a four-minute position on a four-minute horizon ([1bb6b0f](https://github.com/pgen0x/azimuth/commit/1bb6b0fa71ee856b8c842c8e69edbbe39dc77a63))
* **turnover:** judge a four-minute position on a four-minute horizon ([3561534](https://github.com/pgen0x/azimuth/commit/3561534614e37db72f28cf2c45a7779a30f5b291))

## [2.5.0](https://github.com/pgen0x/azimuth/compare/v2.4.0...v2.5.0) (2026-08-13)


### Features

* **exit:** give the LLM one power over exits — deferring a close ([708452a](https://github.com/pgen0x/azimuth/commit/708452aa6499c3f5bc146badd0ea08353b0e3304))
* give the LLM a subtractive role in exits, and stop paying for holds nothing earns ([bbd6704](https://github.com/pgen0x/azimuth/commit/bbd6704ad61e823114ac219c2d70f208288025d8))
* **monitor:** let an AI hold be rehearsed before it is placed ([43ff905](https://github.com/pgen0x/azimuth/commit/43ff905060f308b4aa332f8294e5b3805be89dc6))
* **proposal:** a daily job that proposes thresholds and cannot apply them ([edfed72](https://github.com/pgen0x/azimuth/commit/edfed7210e007ff73252ea69d50a1c5a20a68fdc))
* **robinhood:** settle a filled rung in quote, and stop trusting a mark ([a9751a7](https://github.com/pgen0x/azimuth/commit/a9751a78cf54dd30583a3c585fcaf1b0be371e6d))


### Bug Fixes

* **exit-review:** move the low-yield band back in front of the rule it guards ([6edd77b](https://github.com/pgen0x/azimuth/commit/6edd77b7030595af2e1b54128e8099e79b515ca1))
* **pulse:** stop giving a five-minute signal an hour to prove itself ([9d7d80d](https://github.com/pgen0x/azimuth/commit/9d7d80de3da965e931a78c49bd3e63a505d395b7))
* **weights:** stop the learner ratcheting into its own clamps ([3a447d2](https://github.com/pgen0x/azimuth/commit/3a447d28ef7f8e2df3122657ec2856e3d34dfd75))

## [2.4.0](https://github.com/pgen0x/azimuth/compare/v2.3.0...v2.4.0) (2026-08-12)


### Features

* **robinhood:** carry launches forward for a first-day WETH ladder ([f9bc7c9](https://github.com/pgen0x/azimuth/commit/f9bc7c9f530bd19c35b1c6c7ac7a1e87db2cf36b))
* **robinhood:** carry the pulse registry across restarts ([37afe46](https://github.com/pgen0x/azimuth/commit/37afe46ce49fa99287cc0b05dc5e5317ac57413b))
* **robinhood:** rank the book by churn, and stop nursing a filled rung ([8fe0c03](https://github.com/pgen0x/azimuth/commit/8fe0c03b4834f9870126587c8fe1932b1f84d15d))
* **robinhood:** re-list a filled rung as an ask instead of dumping it ([6e68b77](https://github.com/pgen0x/azimuth/commit/6e68b775160972a9db7a022660555ae20eb213fe))
* **robinhood:** replace the ladders with a churn loop that re-centers ([c3ad3dc](https://github.com/pgen0x/azimuth/commit/c3ad3dcafcc52bbf6479e48d3d233a10c8839c41))


### Bug Fixes

* **robinhood:** a honeypot verdict must outlive the cycle that saw it ([1672201](https://github.com/pgen0x/azimuth/commit/16722012cbc3c6f7b51e7cde2b1190050c1c6e70))
* **robinhood:** a one-sided close pays back in quote, not in swap proceeds ([d7f393e](https://github.com/pgen0x/azimuth/commit/d7f393ed0594ec633ea48d20a952fd57b4457c55))
* **robinhood:** a WETH pin means ether, not the wrapper ([c8ee1a8](https://github.com/pgen0x/azimuth/commit/c8ee1a893173beb157d5caf6241143ce5d697d8f))
* **robinhood:** give up on a close that can never land ([829087b](https://github.com/pgen0x/azimuth/commit/829087b021851694d8b0cd259b344008dc78f1bc))
* **robinhood:** make the ladder answer for the walls nobody trades ([55b8526](https://github.com/pgen0x/azimuth/commit/55b8526f42760720b76b9d7681a79def040353c2))
* **robinhood:** measure a rung's drift from its pin, not from its edge ([a22c6e6](https://github.com/pgen0x/azimuth/commit/a22c6e68809f2bff7138f61e0f6cc2d7f0542e3c))
* **robinhood:** recalibrate turnover gates against this venue's own book ([f67c53d](https://github.com/pgen0x/azimuth/commit/f67c53dfea471db705c89d4dfa5343ee82a5e626))
* **robinhood:** replace the ladders with a re-centering turnover rung, and make its closes honest ([4b52d80](https://github.com/pgen0x/azimuth/commit/4b52d8005b94fa34707c9ccfa336bfd5fea5a7c1))
* **robinhood:** rescue the quote side when a honeypot holds collect hostage ([29f8763](https://github.com/pgen0x/azimuth/commit/29f87634fb543466928b44f1cfe7d9a571907d33))
* **robinhood:** stop a broke wallet from silencing its own candidates ([f20bde6](https://github.com/pgen0x/azimuth/commit/f20bde69bb75cca7b71ba0dd6f3f160bd3d0f10e))
* **robinhood:** stop the pulse sweep from starving its own feed ([09f7d54](https://github.com/pgen0x/azimuth/commit/09f7d54ea54f979adab6955b25e4da8402ac8ff4))
* **robinhood:** turnover rests one rung where the fees were ([578cffe](https://github.com/pgen0x/azimuth/commit/578cffe7411b9744dd3f0d3baded077e2dfbf895))
* **solana:** let the blocklists and the loss floor both expire ([c47b4f6](https://github.com/pgen0x/azimuth/commit/c47b4f67316625bdf00ff3d26ea8962b4f09f217))
* **solana:** let the rug blacklist and pool memory forget ([1ce32d4](https://github.com/pgen0x/azimuth/commit/1ce32d4f531064b53955bb0c0b912b0f71189927))
* **turnover:** stop cutting the SOL side of the book two minutes early ([3eaecf6](https://github.com/pgen0x/azimuth/commit/3eaecf6bb1468f23e266769299a5be2271cae2c5))


### Performance Improvements

* **robinhood:** tick the exit loop at 20s, not ~84s ([e5575f4](https://github.com/pgen0x/azimuth/commit/e5575f4b4394a026c26b03dabfdf1ab41fbac07c))

## [2.3.0](https://github.com/pgen0x/azimuth/compare/v2.2.0...v2.3.0) (2026-08-06)


### Features

* **robinhood:** add gas-topup — buy ETH gas with USDG ([a91be07](https://github.com/pgen0x/azimuth/commit/a91be073eb4a7a813dc538a450e8feb350e869d9))
* **robinhood:** add the ladder idle exit and widen the USDG rungs ([ad6d0a7](https://github.com/pgen0x/azimuth/commit/ad6d0a7bff38d9a444825f25e5a5e9918e87fbc8))
* **robinhood:** add the one-sided ladder modes for WETH and USDG ([66db788](https://github.com/pgen0x/azimuth/commit/66db78868b9f2a3b1b370005688c4fc3855c2b71))
* **robinhood:** cap ladders per underlying, throttle GeckoTerminal ([2026ade](https://github.com/pgen0x/azimuth/commit/2026adec2b21b22b64d40781fb6f75ffe385cfa4))
* **robinhood:** give the stock ladder its own dedup window ([7ba0fa8](https://github.com/pgen0x/azimuth/commit/7ba0fa8d42e22f645f0f27ba2b89873b25ca3739))
* **robinhood:** measure ladder fees on-chain in the state read ([6c5d507](https://github.com/pgen0x/azimuth/commit/6c5d507b61bd13df3b87ffe7424c90c4a986337c))
* **robinhood:** mint the ladder on Uniswap v4 ([14337dd](https://github.com/pgen0x/azimuth/commit/14337dd6618ef0e8ae10a29fe04d6479bead0485))
* **robinhood:** one-sided WETH + USDG ladder modes, v3 and v4 ([1dc93f5](https://github.com/pgen0x/azimuth/commit/1dc93f540c2ff7977cd00e6749ec7e8ab78230a0))
* **robinhood:** read real ladder fees from the Krystal position API ([5698192](https://github.com/pgen0x/azimuth/commit/5698192396ebe17b034d9eb569b4c471f2bcf409))
* **robinhood:** union the ladder feed with a cached trending page ([6756719](https://github.com/pgen0x/azimuth/commit/675671976b26b6b7d4390c69b89dead06e0a77f4))


### Bug Fixes

* **robinhood:** drop the stock-ladder TVL floor to $20k ([a864096](https://github.com/pgen0x/azimuth/commit/a864096efe1cd306079b18e8e2cb8e02cad67bee))
* **robinhood:** judge ladder idleness per wall, not per rung ([7d1fc45](https://github.com/pgen0x/azimuth/commit/7d1fc450d327f3b6b9cbb50c7c49c07fad1b8905))
* **robinhood:** live within GeckoTerminal's real request budget ([1b5e555](https://github.com/pgen0x/azimuth/commit/1b5e5558fcb562dcab826d8a59560b65e1be3789))
* **robinhood:** reject quote/quote pools and stop closing ladder rungs on error payloads ([2080a6b](https://github.com/pgen0x/azimuth/commit/2080a6bbe353ffe5b0399bbf1640ad19c07b70b0))
* **robinhood:** release a fee-dead ladder on age, not a rolling window ([f2fe794](https://github.com/pgen0x/azimuth/commit/f2fe794851e45446b4eec9d5da73be3ca27b25be))

## [2.2.0](https://github.com/pgen0x/azimuth/compare/v2.1.0...v2.2.0) (2026-08-01)


### Features

* **pulse:** screen 30m volatility and drop the momentum gate ([404e3d5](https://github.com/pgen0x/azimuth/commit/404e3d57ea0a026e5193fbe6edfb66e27dbd2040))
* **pulse:** screen 30m volatility and drop the momentum gate ([b3b9b72](https://github.com/pgen0x/azimuth/commit/b3b9b72f215b29b2b09b8961f54ba1d65d977160))
* **pulse:** screen the 5m trending window alongside turnover ([cd3b14f](https://github.com/pgen0x/azimuth/commit/cd3b14f78828f94a435f583b554c2c9dafd56b70))

## [2.1.0](https://github.com/pgen0x/azimuth/compare/v2.0.0...v2.1.0) (2026-07-30)


### Features

* **turnover:** fee-capture mode, Azimuth rename, chain-verified closes ([ac3f2ba](https://github.com/pgen0x/azimuth/commit/ac3f2ba44b0e7d503e5f99edf763d9137b6a6272))


### Bug Fixes

* **deploy:** journal the post-conviction gate that killed a batch ([05a787c](https://github.com/pgen0x/azimuth/commit/05a787cd107911d483482b756d52a9a837b97255))
* **monitor:** verify closes against the chain before believing a failure ([635c2a2](https://github.com/pgen0x/azimuth/commit/635c2a275619e7b1c1e57be8b30416bc2773cb90))
* **turnover:** admit unverified tokens, unstick momentum rejects ([c033f9b](https://github.com/pgen0x/azimuth/commit/c033f9b32dc111602405c171dcd0c3d3ac29d446))

## [2.0.0](https://github.com/pgen0x/azimuth/compare/v1.15.0...v2.0.0) (2026-07-28)


### ⚠ BREAKING CHANGES

* the binary, the Go module path and all three systemd unit names changed. Re-run install.sh, then remove the old units: `systemctl --user disable --now meteora-dlmm-trading-bot sol-dlmm-monitor`.

### Features

* **systemd:** ship all three user units in install.sh ([a99683e](https://github.com/pgen0x/azimuth/commit/a99683eaa7655919d3b70423caf0a6250e736153))
* **turnover:** realign screen bands, arm a tight trailing TP, drop half-size ([127e799](https://github.com/pgen0x/azimuth/commit/127e7996ebf69e2e8ea04fdc85699eb953e497d8))


### Code Refactoring

* rename project to Azimuth ([cc591cd](https://github.com/pgen0x/azimuth/commit/cc591cdb5cba221baecc5742e4e98237da03f882))

## [1.15.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.14.1...v1.15.0) (2026-07-27)


### Features

* turnover fee-capture with sol_bidask entry + churn reseed ([209016b](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/209016b066c7ddfd260ef50fa168f276e30ed6f0))
* turnover fee-capture with sol_bidask entry + churn reseed ([6977ae0](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/6977ae049cfeeff3601272c6425f0255163f72f9))

## [1.14.1](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.14.0...v1.14.1) (2026-07-22)


### Bug Fixes

* give release-please a parseable commit for the sol_bidask merge (PR [#39](https://github.com/pgen0x/meteora-dlmm-trading-bot/issues/39)) ([bc937d2](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/bc937d28cafbe30478a8847706e5e905f90edd18))

## [1.14.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.13.0...v1.14.0) (2026-07-21)


### Features

* sol_bidask default strategy + asymmetric exit overhaul ([bb9ed72](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/bb9ed7273e09a959b9362bc3744d3fe68d29bddf))


### Bug Fixes

* GUARD hard floor matches the new -25% SL and cites the rug gate ([75a5aea](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/75a5aea40d1df73ff35333a3f44e1acf820773db))

## [1.13.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.12.0...v1.13.0) (2026-07-17)


### Features

* auto-unwrap WETH to keep a native-ETH gas reserve ([255d20d](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/255d20d3cc7516317d9298ecc07dc07f80b564a7))
* automatic direct-deploy dispatch for Robinhood Chain (ROBINHOOD_DEPLOY_ENABLED) ([f1504bf](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/f1504bfba4bb6c61a6e7def82776041ca9110bf1))
* copycat guard for Robinhood venue — intra-batch same-symbol collision ([e0ce2f0](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/e0ce2f01f46ca86fe6df55e742b9c41b92ebc862))
* dynamic position sizing for the Robinhood venue (port of compute_deploy_amount) ([11ab447](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/11ab447c8952135545518894eb3dd95481f279f3))
* monitor walks both executors so v4 positions get exits ([14a8af7](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/14a8af70dbb18e6db0b1dd93ac879f29a4a321bf))
* pad gas estimates 30% and label v3 positions by pair ([bfde144](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/bfde144eb18cc3faddd79da4b2706b49cebd54be))
* port external screening + exit upgrades ([8aaa241](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/8aaa241e155a8af42f680ba983de01bf9e46c3d9))
* rh-mature mode — established fee-printers via Uniswap's own gateway ([2853812](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/2853812c60223afc8f4653a51f29d04b2389204e))
* Robinhood Chain venue — GeckoTerminal discovery, screening, GMGN/Blockscout safety gates (observe-only) ([fe9f8f9](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/fe9f8f98ea105b7b26371265940550efe806dec7))
* screening recalibration from the 14d close journal ([3208589](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/3208589629afc93317682d5b5418acc6e5be3c00))
* supertrend/RSI timing gates for the Robinhood venue ([f305db9](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/f305db97e5648805b8fd67108b494bb307634ba1))
* uni_executor.js — Uniswap v3 executor for Robinhood Chain (viem) ([21372c2](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/21372c29b1863b6d68a700c5175429760af414b1))
* uni_monitor.py --report-only + rh_dlmm_position_monitor Hermes cron ([bbcd7e8](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/bbcd7e8b7ab03747ab93a1b26efd3d554a8d3f21))
* uni_monitor.py — Robinhood Chain position monitor with Solana exit rulebook ([77cdc67](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/77cdc671faa329174627588c07685998df252d05))
* Uniswap v4 + USDG — discovery, screening, and live execution (Phases 6+7) ([4057171](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/40571716980ba3133aebc9560427ef601a32d4c0))


### Bug Fixes

* a failed exit sell no longer strands the token side of a close ([1b3e28b](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/1b3e28b2e6639f9b26f875b53193d9599345fb3b))
* GeckoTerminal keyless tier throttles ~4 req/min, not 30 — shrink discovery budget ([44a2a72](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/44a2a727cefef844c6102454c3023e2c8d29c087))
* MinReserveUSD 8000-&gt;2500, was killing 73% of pools before any real gate ran ([3f003b6](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/3f003b62fd98d7584f4764f1575d93cdfda062e1))
* monitor loops froze DRY_RUN at launch; GeckoTerminal 403'd the Python UA ([61f5423](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/61f5423c55fa77dac0a628456b5fd628dd26ec3f))
* never journal tokenId="unknown" — orphan disables monitor SL/TP ([5fe73e8](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/5fe73e826c09532cd74f7d2625cbf03384ceb0f5))
* price the position at what the mint actually took, not what we offered ([09e1a8e](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/09e1a8ed54bb87ea4002d7349857c6a539cd00b9))
* strip executor JSON tail from the Robinhood deploy report line ([9ccef1a](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/9ccef1a2e41ec284084a35daebb83bae37e71b64))

## [1.12.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.11.2...v1.12.0) (2026-07-13)


### Features

* deterministic batch picker (direct deploy mode) ([d438b9e](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/d438b9eb9ec99639d5c81f91a4aaa2054f49dfd3))

## [1.11.2](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.11.1...v1.11.2) (2026-07-10)


### Bug Fixes

* version badge lost color segment on release-please bump ([f7fae01](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/f7fae01e9999d44c00372899fd32d6381a0d5996))

## [1.11.1](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.11.0...v1.11.1) (2026-07-10)


### Bug Fixes

* guard against phantom -100% PnL reads from the Portfolio API ([d0a0132](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/d0a0132c1de8fa6be1380e36c514d7844c1d244e))
* guard against phantom -100% PnL reads from the Portfolio API ([77c14d0](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/77c14d07e5510465886a05a46eff61b750765e89))

## [1.11.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.10.0...v1.11.0) (2026-07-10)


### Features

* balanced_tight two-sided strategy + GMGN insider/bundler hard gate ([a09d775](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/a09d775e2d5550919f8b333b7fe38fc5db11d8d7))
* balanced_tight two-sided strategy, GMGN rug gate, unmark-on-close ([b1b99b3](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/b1b99b3f3521164b59a6f776dca7548853f2c073))
* clear signal-seen marker on position close (unmark-on-close) ([5d81a33](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/5d81a3358947cd9101f3f4c01f03924fb1b1c616))

## [1.10.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.9.0...v1.10.0) (2026-07-09)


### Features

* GMGN holder-quality enrichment for signal candidates ([7309540](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/7309540e6f49d88135a8e1b65c1ae6483783b113))
* GMGN holder-quality enrichment for signal candidates ([e715bb5](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/e715bb531b27f61ae1cff32d389ff270861197fe))
* mode-scoped dedup window for casual (CASUAL_SEEN_TTL, default 6h) ([fb383c5](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/fb383c55f4dc1eb5801f3f335171d00d2bff0e12))
* mode-scoped dedup window for casual (CASUAL_SEEN_TTL, default 6h) ([66ba00d](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/66ba00daafecc5d8f5dd939c867e76de851eb9a8))

## [1.9.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.8.0...v1.9.0) (2026-07-09)


### Features

* **cron:** 1h-momentum override in position-monitor GUARD ([75d1008](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/75d1008e0d868ccd888c38885aedae8d18b6f537))
* **monitor:** sustained-downtrend exit rule in the 20s loop ([6edce3a](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/6edce3ad0ea51f864a40dc6c0e7210a7486b9455))
* **turnover:** fast-cycle — no trailing TP, 2h dedup window ([18d868d](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/18d868dcdd12d18d1a000c8b87eaa406b90e735c))


### Bug Fixes

* **cron:** forbid fee/TVL as HOLD justification for OOR positions ([784633d](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/784633d7c62324768afca6c68a0126a2257f373f))
* exit discipline + turnover fast-cycle ([d685923](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/d68592333303ca83ada145669f3142d8ac01e22c))
* remove hardcoded wallet address fallback from web3 scripts ([3148c70](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/3148c7046a7a9af268e8c58c87b4c50db8f1e715))

## [1.8.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.7.0...v1.8.0) (2026-07-08)


### Features

* **skill:** dlmm_stats.py scoreboard + operator-configurable report timezone ([fe96923](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/fe96923b6c9bfdf4c656466a991747e71f4fbcd6))
* **skill:** fast-cycle scoreboard + operator-configurable report timezone ([afd9da8](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/afd9da81c85e3ee68adecd183688dd0ff89b91f6))

## [1.7.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.6.0...v1.7.0) (2026-07-08)


### Features

* **skill:** instant script-side event alerts + 30m monitor cron ([4aa6315](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/4aa6315180c959f0509ec81b503c8017f7adcc6e))
* **skill:** instant script-side event alerts, stretch monitor cron to 30m ([b708caf](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/b708caf56f934d88965ed857d9407feaf0466728))

## [1.6.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.5.0...v1.6.0) (2026-07-08)


### Features

* **install:** ship the 20s monitor-loop systemd service ([06d7d94](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/06d7d941aabe7be0970c6c77c45da38b01db5fb8))
* **skill:** turnover fast-cycle — 2m OOR fuse, PnL circuit breaker, fee compounding ([ba294c9](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/ba294c97477f00ea2dfc5b2813c0163eda9c5cc7))
* **skill:** turnover fast-cycle — 2m OOR fuse, PnL circuit breaker, fee compounding ([330a854](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/330a8544aad5238dc9d84b0e5cfb8d2a4c2692a7))

## [1.5.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.4.0...v1.5.0) (2026-07-08)


### Features

* **skill:** extend OOR rebalance to casual and multiday modes ([362cfba](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/362cfbafd4b084045a6770c8646a2636a2cd5be6))
* **skill:** extend OOR rebalance to casual and multiday modes ([2eb4bae](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/2eb4bae92b7152a6f9f824de3ffe3ab21b9046a7))

## [1.4.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.3.0...v1.4.0) (2026-07-08)


### Features

* **skill:** bid_ask bin shapes + fast-cycle turnover OOR rebalance ([6c2a2e3](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/6c2a2e35b65d8d2faabd88a63946401e6fb0ea9b))
* **skill:** bid_ask bin shapes + turnover OOR rebalance ([7833c3d](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/7833c3d681a83c1727faa64d884f4d30d0a57a65))

## [1.3.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.2.0...v1.3.0) (2026-07-07)


### Features

* **scanner:** cooldown-aware screening + shorter casual harvest cooldown ([0e52fc7](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/0e52fc7ea5281c11013cffb466dc65a2b2ad2e78))
* **scanner:** cooldown-aware screening, PVP rival detection, casual harvest cooldown ([59b79c3](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/59b79c38c8a584ed0f3bc165060bc746d24e1911))

## [1.2.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.1.0...v1.2.0) (2026-07-07)


### Features

* **hermes:** weights-aware pick, audit hard-reject, lone-candidate rule ([f5c7daf](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/f5c7daf0ddf75b1b41d0cfb96e27068b1ef352b2))
* **scanner,skill:** degen fallback, pool-history payload, low-yield pool cooldown ([63a7363](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/63a736385b754a66096c6fad69c8b2a0c072ad3e))
* **scanner:** audit gate, lone-candidate conviction gate, degen payload fields ([129dbb5](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/129dbb5705ea26f89327b1cd3b5d39b3645c6cec))
* **skill:** pool memory, repeat-deploy cooldown, darwinian signal weights ([e14bd9c](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/e14bd9cbd558841f97f35433561d0bf58f0bdee3))


### Bug Fixes

* **hermes:** forbid execute_code wrappers, treat empty stdout as failure ([7f829af](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/7f829af6c33f47f04d7c176639c8de2702a06137))
* **install:** preserve profile secret/delivery/model on subscription re-merge ([b6e5f71](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/b6e5f71eebfeb79dda93045c445b5ccf7fad4232))

## [1.1.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v1.0.0...v1.1.0) (2026-07-06)


### Features

* **monitor:** compact position status card ([022d84b](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/022d84b9d30298ae347db72c514e7748931ba85e))
* **monitor:** script-side report delivery via hermes send ([9e2531b](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/9e2531bd8b775eb5c243eeb5053572e6f605706a))
* **scanner:** add turnover fee-capture mode ([53f7af0](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/53f7af0ca91516fcb0e2b1aae46664befd58c6cd))


### Bug Fixes

* **hermes:** require execution proof before DEPLOYED reports ([b9be444](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/b9be444a762e245791a6e6fa58a3213d1fb912ce))
* **pipeline:** validate --from-signal record before use ([e116975](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/e1169750f194aaa8fe92962f52918581f8cefaeb))

## [1.0.0](https://github.com/pgen0x/meteora-dlmm-trading-bot/compare/v0.1.0...v1.0.0) (2026-07-05)


### ⚠ BREAKING CHANGES

* rename repo to meteora-dlmm-trading-bot for SEO, add keyword-rich README intro

### Features

* loosen casual fee gate, trailing gap-through grace, reject tally; scrub instance-specific refs ([e0b3fc0](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/e0b3fc05174f301bd8bd2d231741823767e61162))
* **skill:** asymmetric-exit fixes — emergency SL floor, profit ratchet, journal reconciliation ([c4c4369](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/c4c4369a8763c87ccc5c4f927ea538001485bd28))


### Miscellaneous Chores

* rename repo to meteora-dlmm-trading-bot for SEO, add keyword-rich README intro ([768ed17](https://github.com/pgen0x/meteora-dlmm-trading-bot/commit/768ed17f54da62035772b3c6a3f265d4cd817bb5))

## [Unreleased]

### Changed
- Casual screening `MinFeeTVL` lowered 0.3 → 0.1. The discovery API's
  `fee_tvl_ratio` is scoped to the queried timeframe, so for the 30m casual
  window 0.3 demanded a ~14.4%/day fee pace and passed ~0 pools outside meme
  frenzies (live probe: 30m median ratio ~0.01%). Diverges intentionally from
  the Python pipeline's `max(0.3, 0.15)` — see the comment in `screen.go`.
- Scanner cycle log now appends a per-gate reject tally
  (`rejects[fee/TVL=36 non-SOL_pool=12 ...]`) so screening behavior is
  observable without a custom probe.
- Trailing take-profit gained a one-tick gap-through grace: when PnL wicks
  below both the ratchet floor and the +0.3% round-trip-cost lock between
  monitor ticks, the close is deferred one cycle instead of realizing a loss
  labeled "take-profit". Slow bleeds still close one tick later; the
  emergency stop-loss floor is unaffected.
- Template and asset copy scrubbed of instance-specific references (agent
  name, wallet-history stats) — the repo is public; deployment personalizes
  via the profile.

### Added
- `dlmm_reconcile.py`: audits the local close journal against the Meteora
  portfolio API (ground truth) — flags unjournaled closes and PnL divergences.
- Weekly journal-reconciliation cron job (Monday 09:00) added to the cron
  template; template regenerated from the live profile jobs (all 5 jobs,
  chat ids and profile paths re-templated).
- Monitor journals every close to `memories/dlmm_closes.jsonl` with a uniform,
  API-verified schema (previously the journal missed ~95% of closes).
- Emergency stop-loss floor 3pp below the configured hard SL: closes
  immediately, bypassing the age grace, AI holds, indicator timing, and
  `--report-only` (opt out with the new `--no-enforce` flag).

### Changed
- Trailing take-profit now uses a profit-ratchet floor (peak ≥5% locks +2%,
  ≥10% locks +6%, ≥20% locks 70% of peak) instead of a flat drop from peak;
  SOUL trigger lowered 5% → 3% (close-history analysis showed the 5% trigger
  almost never activated).
- Hard-SL grace period is now conditional (young AND in-range AND
  fee/TVL ≥ 10%) instead of unconditional 15 minutes — the unconditional
  grace let dumping positions ride far past the SL before it fired.
- Emergency close reasons can no longer be overwritten by softer rules
  (pumped-above / OOR / low-yield) that fire in the same cycle.

## [0.1.0] - 2026-07-02

Initial beta release. Everything below was consolidated from pre-release
development history into this first tagged version.

### Added
- Go daemon (`mdtb`): continuous poll ▸ screen ▸ dedup ▸ forward loop against
  Meteora's public pool-discovery API.
- Dual-mode screening: `casual` (30m, volume-spike plays) and `multiday`
  (24h, quality holds), each with independent thresholds and isolated
  position budgets.
- Layered risk gates: TVL, fee/TVL, market cap, holder count, organic score,
  top-10/dev supply concentration, mint/freeze authority, Jupiter shield
  status, and a best-effort DexScreener downtrend filter (degen-score and
  bin-step gates ported from the upstream Python pipeline).
- Batch AI-Pick signalling: one HMAC-signed webhook per cycle carries every
  qualifying pool as an array, replacing first-come-per-pool sends so the
  agent compares the full batch before deploying.
- Pluggable dedup store: in-memory, or Redis with a per-pool rolling TTL
  (`SetNX`, not a shared-set `SAdd`+`Expire`, so pools don't dedupe forever).
- `solana-dlmm` skill: `dlmm_pipeline.py` (ingestion/deploy), `dlmm_monitor.py`
  (exit management — stop-loss, trailing take-profit, out-of-range, and a
  Close GUARD that refuses to close a healthy in-range high-fee position),
  `dlmm_executor.js` (on-chain execution).
- `install.sh`: wires the skill, webhook subscription, SOUL.md section-9
  template, and DLMM-relevant cron job templates (5m position monitor, daily
  self-improvement review) into a Hermes profile, and builds the daemon.
- `docs/SIGNAL_SCHEMA.md`: the webhook payload contract.
- `CLAUDE.md`: architecture and convention notes for AI-assisted development.
- `./mdtb -version` / `main.Version` for reporting the running build version.

### Changed
- `assets/skill/scripts/` is symlinked into installed profiles instead of
  copied + `sed`-rewritten — edits in this repo now take effect in every
  installed profile immediately. Scripts resolve their own profile directory
  at runtime instead of relying on an install-time path substitution.
- `dlmm_executor.js` resolves its own path via `process.argv[1]` rather than
  `__dirname`, since Node always resolves symlinks for the latter (unlike
  Python's `__file__`), which broke wallet-key lookup once scripts became
  symlinked.
- npm dependencies for the skill are installed at the repo level
  (`assets/skill/node_modules`), not per-profile, since `require()` resolution
  follows the same realpath-through-symlinks behavior as `__dirname`.

### Fixed
- Webhook report formatting switched to a native pipe-table (code-block
  fencing was falling back to legacy MarkdownV2 and leaking literal escape
  characters).
- Audit-token reject gate loosened to stop over-rejecting on non-critical
  risk levels.

### Security
- Removed hardcoded Helius/QuickNode RPC provider keys that had been
  committed in plaintext since the initial commit. `dlmm_executor.js` now
  reads `SOLANA_RPC_URLS` from the profile `.env`, falling back to the public
  mainnet-beta RPC if unset. Git history was scrubbed
  (`git filter-repo --replace-text`) and force-pushed; the original keys were
  rotated at the provider regardless, since history rewrites don't un-expose
  something GitHub already cached.
