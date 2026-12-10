# AI pre-review notes

Running notes kept while the AI pre-review batches ran (Dec 2026): items worth a human check,
conflicting calls between batches, probable duplicates the agents could not confirm, and data issues.
Recommendations themselves are in `data/ai_prereview.csv` (latest row per pair wins).

Follow-ups since these notes were written:
- Accelerator rule: a standard accelerator / incubator check is a separate deal from the round that
  follows, unless the source explicitly says the round's announced total includes it. Re-applied to all
  existing recommendations (rationales prefixed "[accelerator rule, was ...]").
- Companies with conflicting calls or corrections are decided once per company in the app's
  Conflicts tab; the probable-duplicate companies are flagged "duplicate risk" at the top of the queue
  (both in `data/review_flags.csv`).
- Data issues listed below (WineFi, Voltz/Volt Protocol, dHEDGE, Insert Stonks, Artiox) are fixed as
  manual row overrides in `data/row_overrides.csv`; the unverified Boson $6.5M and Gull Network $1.6M
  corrections were removed.

---

# Pre-review loop notes (items to check), batch 6+
- b6: RealBlocks Y $17M (Series A $7M 2020 + $10M ext 2023) - if 2020 row exists separately, check. Bonifii/CULedger Y $10M (PB $18.5M looks double-added). Affyn unsure (cumulative $20M).
- b6: NPC Labs N medium (pre-seed $3M + seed $18M same day; some report one $21M). Oasys unsure (PB row may merge token sale + strategic). Dealroom prompt-injection title seen again (ignored).
- b6: IYK, Magna Y medium where PB = seed + separate earlier pre-seed (should likely be N + correct PB to seed; brief clarified from b7). Prometheum Y $20M (Sep 2024 $9.3M close). Raiku Y $13.5M (PB $18.25M unexplained).
- b6: Upland N medium (PB $2M row lists Series A investors - maybe 2nd close). Aryze unsure: two identical rows, no source found.
- b7: Aleph Zero unsure (PB $14.8M probably includes $2.9M seed). CipherTrace N medium (no source for ~$3M 2018 round). Holiday Swap unsure leaning Y.
- b7: ShelterZoom Y low with PB cut to $6M (may drop earlier raises). ZAP: $15M is cumulative (seed+private+$12.1M vault sale); one pair Y medium, one unsure - check. Parfin Y $16M (2nd close unconfirmed). Theta PB corrected to $9.8M. Zoop Y low. B3i Mar 2019 $7.11M treated as tranche (Y medium). FOAM Y medium (Placeholder stake). CipherTrace: N in one pair, unsure in another.
- b8: Bolt Labs Y medium, PB cut $13.3M->$9M (separate $4.3M seed must exist as its own row). Fogo N medium, PB cut to $8M (check $8M row not already present). Cymbal Y medium $18.5M in both (split unverified).
- b8: Node40 Y low $12M (Cardone $4M part of Series A?). Pixion Y medium ($12.4M may be cumulative; amounts left).
- b8: Victoria VR unsure (PB $13.5M cumulative). U2U unsure. CloudTech Y medium: A$14M Series A, neither row's USD amount right - manual fix needed. BugsCoin/Star Nest Y rest only on TechFlow. Opacity: Y in one pair, unsure in another.
- b8: Dogami Y medium $14M (seed + extension a year later). U2U Y low in one pair, unsure in another ($13.8M may include Nov 2023 $10M).
- b9: DSRV Y medium ~$21.12M (KRW 30B Series B in two phases; USD figure varies). Mnemonic Y medium, PB cut to $6M seed extension.
- b9: LightLink Y medium $6.2M (PB $11.5M unexplained). Félix Pago Y medium, both corrected ~$11.1M->$15.5M (inferred partial close). Coinhako N medium.
- b9: Raiku pre-seed vs seed N medium (announced together as $13.5M; b6 had Raiku Y $13.5M) - inconsistent, decide. Pieverse N medium (PB cut to $3M on weak source). Namebase N, Superdao N (weaker).
- b9: Solana Labs Y medium (Form D + D/A, amounts unverified). Matr1x N medium (OKX strategic Jan 2024). Botanix Y high, PB cut to $8.5M seed.
- b10: DecentralGPT N medium (PB cut to $7M, weak source). Symbiosis N medium (PB cut to $2M seed, inferred). XMAQUINA Y medium. Coinme Y medium borderline.
- b10: Balance (PB row dated Sep 2024, amount/investors match Nov 2024 node sale) unsure. Hubble N (may need PB $6.4M). Pod Network unsure (a16z CSX $0.5M likely part of seed). Boson N: Block $10M is cumulative pre-public-sale total, no correction.
- b10: vlayer 2 pairs cited The Block -> auto-downgraded to unsure/low on add. Symbiosis unsure in another pair (N in b10 part 3). Falcon Finance Y medium (PB may blend WLF Jul 2025 deal). Matr1x Y medium (Sep 2022).
- b10: WOO 2020 Dragonfly $10M vs Fenbushi strategic N medium (may be tranches). TON Cypher N medium. Diamond Standard unsure leaning Y.
- b11: GTE N medium, PB cut to $6.94M seed - $1.5M pre-seed then counted nowhere. Ultiverse N high (PB cut to $5M Binance Labs). Fingerlabs Y medium $9.03M (KRW figure uncertain). Artiox N high but both amounts look like valuations.
- b11: Ultiverse Y medium in other pair (PB->$5M, matches Block $5M). Meson N medium (PB may be cumulative). Game Space unsure. Hubble 2nd pair: may be a different project (Hubble Exchange). Dinari Y medium (tranche; check separate $7.5M seed row). Eclipse N medium despite flag 'announced together as $15M' (pre-seed + seed named rounds). Coinhako N medium again. Arpeggi unsure (PB may be cumulative).
- b11: Boson N (2 pairs) with $10M rows corrected to $6.5M - a computed figure, not from a source; ignore that correction unless verified. GTE N (2nd pair, same). TEN/Obscuro Y $9M (3 tranches). Dusk Y (Binance Research). Cometh N (X post only).
- b12: Hypernative Y medium $9M (no source for $2M ext). OpenGradient 3 pairs Y medium assuming a16z CSX $0.5M inside $8.5M seed. PATTERN: a16z CSX $0.5M accelerator rows (vlayer, Pod, OpenGradient) - agents differ on whether inside the seed; user should set a rule. Ethlas N medium.
- b12: Kikitrade Y medium $12M (Howard $4M ext vs strategic). EpiK N medium (PB->$5M, undated release). Globacap Y medium $9M (Series A ext incl JSE). Ex Populus/Nibiru/NXM tranche totals. Compound both rows -> $8.2M.
- b12: Ethlas - one pair Y (PB $8.7M = $2.7M seed + $6M ext, uncorrected) and another N ($2.7M seed vs $8.7M) - conflicting; if both accepted the $2.7M is counted twice. InfiniGods unsure (PB maybe misdated Series A). AgriDex Y, PB cut to $4M strategic. OpenGradient: unsure in this part, Y in part 3.
- b12: Skyfire Y medium $9.5M (a16z $0.5M pattern). Sooho.io Y medium $9M (A + A ext announced separately). Karmaverse N medium, PB needs correction (no figure). Caldera N medium (Alliance accelerator). Trusted Key unsure. Geodnet Y low.
## Batch 13
- DeepLink: conflicting calls across pairs (b13 part3 Y low, part4 N medium); PitchBook $8M may aggregate April angel+Series A and DePIN X strategic.
- Karmaverse Y with PB amount corrected to $6M (PB $8M may add $2M seed); rests on snippets.
- Pond Y medium but PB lists different website (joinpond.ai) - possibly a different company.
- Lithium Y: $5M seed + $2.6M extension treated as one $7.6M seed (announced separately).
- Thirdverse Y: Series D + Nissay extension = $11.3M in both amounts.
- Cambridge Blockchain N: $3.5M Series A extension a year after ~$7M Series A; tranche rule may say Y.
- Solayer N; PB amount corrected to $12M (company blog).
- Colexion Y medium, both rows set to $5M; Block's $8M unsupported.
- River unsure (Maelstrom + Justin Sun $8M vs $12M strategic round).
- Initia: part2 Y with PB amount corrected to $7.5M; part1 N on another pair - check consistency.
- GEODNET unsure (ParaFi Dec 13 year unclear); DeFli Y low (press release says $23M Series A).
- MathWallet unsure in 3 pairs (leans N: $7.8M release names only Alameda/Multicoin).
- Sending Network cites Bitget News; DeepLink cites Odaily (weaker sources).
## Batch 14
- Onramp Invest Y medium: $4M May 2022 row treated as early close of $7M Series A; both rows set to $7M; no source states tranche.
- MetaCene N medium; PB amount corrected to $5M (seed), Binance Labs incubation separate.
- Interlay N medium ($3M seed Jul 2021 vs $6.5M Dec 2021).
- Omega: PB amount corrected to $6M = total "across three rounds" (cumulative figure - possibly wrong for one row).
- Donut PB round -> pre-seed. Huancang, Yet Another Company: no credible source.
- Dexalot Y medium: row A investors look like Blizzard Fund backers; A corrected to $7M seed.
- MixMob N medium: Nov 2021 Solana Ventures/DeFiance round may be folded into Feb 2022 $7M seed (duplicate risk).
- AminoChain N (2 agents): PB $7.07M = $2M pre-seed + $5M seed; corrected to $5M seed 2024-09-25.
- Nodepay N: Block $7M is cumulative total after second round; not corrected.
- Fragmetric N in 3 pairs: PB seed close date 2024-11-04 looks wrong (seed announced Feb 2025); a Feb 2025 Block row may be the real match. CoinGape source is sponsored.
- Radius N: PB row looks like a different company (radiustechnologysystems.com).
- Wincast unsure (probably one round); Zoth PB corrected to $2.5M seed; KYD a_amount $7M.
- Spindl: Y vs 205647-04T, unsure vs $4M row 220844-26T.
- Weaker sources: AiCoin (GTE), Odaily (Fragmetric).
## Batch 15
- CONFLICT Zoth PB 251470-99T: b14 corrected to $2.5M seed; b15 corrected to $4M strategic 2024-08-05 (row lists seed lead BFF, Feb 2024 date - reads like seed). Pick one.
- Pell Network N: PB $6.5M = $3M pre-seed + $3.5M Jan 2025; corrected to pre-seed $3M (against literal cumulative rule).
- BlockSwap unsure: $6M row may be expanded total of $2.5M round (duplicate risk).
- CONFLICT Pell PB $6.5M row: part1 corrected to $3M pre-seed 2024-10-16; part4 corrected b_amount to $3.5M (later round). Pick one.
- Nori Y low: $1.22M Apr 2023 Form D row treated as early close of $6.25M round; a_amount set to 6.25M (inference).
- Bluefin unsure (leans Y): pre-seed investors match $6.4M seed post.
- FLock unsure: only The Block says the $6M seed brought total to $8M.
- Obol unsure but almost certainly one round (same $6.15M, lead, dates a day apart); only source The Block.
- Unite Y: PB $6.45M = 2022 $3.45M seed + 2024 $3M extension; PB corrected to $3M.
- Altitude Y: $6.1M = $2.1M pre-seed + $4M; check for a separate pre-seed row.
- Runs.com correction to $1M rests on CoinIdol only.
- Primus Y x2: PB $3.5M row set to $6.5M (pre-seed+seed combined per ChainCatcher snippets, unopened). If pre-seed announced separately -> N.
- Oort Y: PB $4.2M Series A set to $6.2M (Computecoin raise same day; CoinJournal snippet).
- MetaOne unsure: PB $6M may be cumulative of $2M + $4.2M rounds.
## Batch 16
- Code4rena Y medium: PB $1.5M Series A (Paradigm) matched to $6M ARENA token purchase; b_amount set to $6M.
- Pixelverse Y: $2M Jul 2024 extension -> $7.5M total in both rows.
- FLock unsure again ($6M seed vs $2M row); ForN unsure (cumulative amounts).
- N medium with only one round sourced: Zecrey, ParaState ($1.3M row), MyShell, Puffer.
- Radix PB 139402-72T: $5.89M = $1.9M SAFE + $4.1M; corrected to $4.1M 2020-07-09.
- Sarcophagus Y medium: $3.67M Dec 2021 raise treated as part of $5.47M Jan 2022 DAO raise; unverified (else N).
- Ferriswheel/CoinBurp N medium: $6M Jul 2021 may include $2M May 2021 seed (duplicate risk).
- MetaOne N vs $1.2M seed; PB $6M likely cumulative (consistent with b15 note).
- BlockSwap: b16 Y medium (PB $6M vs $2.5M round) vs b15 unsure on a related pair - check consistency.
- Vault Y medium: PB $5.85M Series A1 (Jun 2023) treated as later close of $4M Series A.
- Suilend Y: both rows $6M = $2M Feb 2024 + $4M Dec 2024 (two raises 10 months apart merged).
- Ethlas N medium again ($2.7M seed vs $6M extended seed; tranche rule could say Y ~$8.7M) - still inconsistent with earlier Y.
- Dora N medium: Block row date corrected to 2024-07-09 ($5.5M round).
- Decent Y ($8M both rows; possible separate pre-seed). Cysic Y ($6M on Block row; tranche detail only from The Block via CoinCu/AiCoin).
- Voltz PB 191980-81T is actually Volt Protocol (N high on both pairs).
## Batch 17
- Fermah unsure: another a16z CSX $0.5M pattern case (8 days before $5.2M seed).
- Lockchain.ai Y medium: $4.42M Form D (aggregator only) read as early close of ~$5M Series A.
- RCRDSHP N medium: Jun 2021 pre-seed unsourced.
- Corrections: KIRA B $2.2M, Aura Network B $2.5M.
- Fermah unsure in 2 pairs (a16z CSX $0.5M pattern).
- Xverse Y medium: May 2023 Alliance DAO accelerator row matched to Aug 2023 $5M seed (accelerator pattern again).
- Valiu Y medium (2 pairs): PB $2.45M treated as tranche of $5.25M seed raised over ~2 years; PB set to $5.25M.
- NAOS unsure/N mix: Crypto.com/Coinbase strategic add-on vs $5.1M round.
- iBLOXX ($1.36M -> $5M) and Atlendis ($5.18M -> $4.4M) PB amount corrections.
- Aqgromalin Y (3 pairs): $1.5M Surge accelerator row set to $5.25M Pre-Series A (accelerator pattern; Surge share unsourced).
- HaloFi PB amount corrected $5.07M -> $1.25M seed.
- LeverFi N medium ($5M Unicorn-Verse via TechFlow vs $2M DWF).
## Batch 18
- Lithium Y again ($7.6M both rows) - consistent with b13.
- Vivid Labs unsure only for lack of source; same amount/date/investors -> very likely Y.
- Highstreet N medium (2 pairs): PB $5M row close date 2021-10-21 muddies Aug vs Oct round.
- EnjinStarter Y medium: TGV $3M Jan 2022 treated as first tranche of $5M Series A (Jul 2022); $5M both rows.
- Ultiverse N medium: $4.5M token seed vs Binance Labs $5M equity a week later (could be one package).
- Plena seed Y medium: only Binance Square repost; PB $3.71M vs $5M unexplained.
- Kima: Y in part3, N in part1 (different pairs?) - check consistency.
- Weaker sources: TokenInsight, ChainCatcher, TechFlow, Binance Square, blockchain.news.
- LeverFi N (4 pairs total): $5M Unicorn-Verse only on DefiLlama/TechFlow; if wrong, duplicates.
- DoinGud Y medium: Block May 2021 date vs Sep 2021 seed.
- Alliance DAO accelerator rows: Xverse Y, STEPN unsure/N, AI Arena unsure - same pattern as a16z CSX; needs one rule.
- Enjinstarter Y in 2 pairs ($5M both); double-count risk if separate Jan 2022 $3M row exists.
- Beoble a_amount set to $7M; Lifeform N (IDG round only in databases); Bitlayer/Fidenza N.
## Batch 19
- Atlas N: TechCrunch calls it one $6M seed made of two rounds ($1.5M + $4.5M) - reviewer may prefer Y.
- NEBRA (2 pairs), Pimlico N: a16z CSX accelerator pattern (treated as separate).
- XP.network, Sigmadex unsure but very likely duplicates (no credible source). IntentX unsure: PB $4.3M = $2.5M seed + $1.8M strategic.
- Metrika PB amount $4.86M -> $4M.
- Arthur Mining vs Arthur Inc Y low (LinkedIn only); Arthur also unsure in part 4.
- LightLink Y: $4.5M + $1.7M extension = $6.2M extended seed in both rows (SiliconANGLE).
- NuCypher N; token-sale row date corrected 2017-12-12. Sablier pre-seed row dated 2024 but blog says 2022 (not corrected).
- Spill Y medium (b15 unsure on another pair): PB $4.75M = $2.75M pre-seed + $2M seed extension.
- Printr Y high: both rows set to $2M extension; the $2.5M Jan 2025 pre-seed then needs its own row (Pulse 2.0 source).
- PolySign Y medium: SEC Form D only; $4.29M unverified.
- Pimlico N in 3 pairs (a16z CSX pattern).
- CONFLICT NEBRA: part3 Y on 2 pairs (Tech.eu: $4.5M incl. a16z $0.5M; $4.5M both rows) vs part4 N on 2 other NEBRA pairs. Needs the accelerator rule.
- IntentX Y high (part3): PB $4.3M corrected to $1.8M strategic; Nov 2023 $2.5M seed may be missing. part4 unsure on other pair.
- Lockchain Y: Block $4.4M Dec 2024 corrected to $5M Series A (Feb 2025).
- YGG unsure: PB combines Jun 2021 BITKRAFT date with Aug 2021 a16z $4.6M.
- Terrace unsure leans N.
## Batch 20
- OpenCover N medium: Block row corrected to $200K Base Ecosystem Fund, but PB/Block dates a day apart.
- Yuliverse N medium: Block date 2024-03-20 matches neither event.
- Nirvana Labs N medium ($5.7M = $1.7M + $4M inferred).
- Itheum Y: Mar 2022 money extends Jan 2022 $1.5M seed to $4M; $4M both rows.
- Blocksense Y: a16z CSX $0.5M row treated as part of $4M pre-seed (accelerator pattern).
- Mirror World N low (MH Ventures deal only in databases). Siren unsure (likely separate). Aura Network unsure (LD Capital strategic).
- CONFLICT Itheum PB $4M row: part1 set $4M on both rows (tranches); part3 set PB to $2.5M (separate from $1.5M Jan 2022). Pick one.
- MeshMap & Blocksense Y: a16z CSX $0.5M rows set to $4M (accelerator pattern).
- Metis: Y in part1, N in part3 (different pairs?) - check.
- B3i unsure (IRB Brasil Re / China Pacific stakes same round?); GamesPad unsure leans Y.
- DIN N: PB $4M row date corrected 2022-07 -> 2023-07-05 seed (Binance Labs); Block row is Oct 2022 accelerator pre-seed.
- Ducat unsure, leans Y (PB $4M probably cumulative; only databases).
- GAM3S.GG Y: PB amount $4M -> $2M seed.
## Batch 21
- U2U Y medium (V3V strategic + IDG $3.8M as one rolling seed; closed $13.8M) - U2U was inconsistent earlier too.
- JustPaid unsure: YC $0.5M standard check vs $3.5M seed (accelerator pattern, YC variant).
- Swoop Y: PB amount $3.5M -> $1.5M (mixed with Swoops NFT game). Vaas Y despite website/round mismatch (identical investors).
- BlockchainSpace N x2 ($2.4M strategic vs $3.75M seed 12 days apart).
- CONFLICT U2U: part4 Y (V3V+IDG one rolling round) vs part1 N (KuCoin vs IDG) - all part of $13.8M total; needs one decision.
- Centrifuge: part1 Y vs part4 unsure (SAP.iO accelerator) - check.
- Plena Y: Pivot Mar 2024 strategic treated as part of $5M Apr 2024 round; b_amount $5M.
- Wyre unsure but looks like one Series B extension (same date, Pantera lead).
- Kravata unsure: Alliance DAO demo day row vs $3.6M seed (accelerator pattern).
- B3i N (separate CPIC and IRB stakes); Polkadex b_amount $3M.
- CONFLICT Centrifuge: part1 Y, part3 N x2 (SAP.iO accelerator separate), part4 unsure.
- CONFLICT Cambridge Blockchain: b21 Y high vs b13 N medium.
- Sarcophagus Y: $1.80M and $3.67M rows as tranches of $5.47M (both rows) - consistent with b16.
- RealBlocks Y medium (seed closed by BlockchainK2 $500K; total $3.1M vs $3.6M disputed).
- AnyLog unsure but identical $3.79M same date (no credible source). nft42/Hubble unsure (accelerator pattern: Outlier, Alliance DAO).
- Stablecorp Y medium: PB $3.62M closes Sep 2025, different investor (maybe a later extension).
- Decent unsure x2 (YC $0.5M vs $3.5M seed - YC accelerator pattern); Block seed date Mar 2022 looks wrong.
- THORSwap unsure: PB $1.5M row may be Thorstarter (different project).
- BlockGen vs Block Green N (different companies).
## Batch 22
- Notebook Labs x2, Primus N: no-amount accelerator rows (Binance MVB, Stanford, Berkeley Xcelerator) called separate.
- Decent unsure again (YC $0.5M).
- VeriTX unsure but identical $3.05M Dec 2021 -> very likely Y.
- Block360 Y medium: Block BeeChat strategic (Mar 2018) vs PB $3.14M Series A1 (Jun 2018); paid press release via snippets. (Block360.Pro was unsure in b19.)
- Swan Chain N high: Block seed date Jul 2024 may be wrong (FilSwan Jan 2023).
- Voltage Y medium: PB $1.7M partial of $3.4M round; b_amount $3.4M.
- Folks Finance unsure (Black Alpha strategic unsourced); Stackswap unsure.
- GEODNET N: PB row date corrected to 2024-02-28 seed; PB may blend Feb 2024 seed with Oct 2024 Animoca deal. GEODNET calls varied (b13 N/unsure).
- Sekai Y low: a16z CSX $0.5M row vs $3.1M seed (accelerator pattern).
- Folks Finance: Sovo Y ($3.2M Series A), Danu unsure (Series A tranches Feb-Nov 2024).
- Atato Y: both rows $6M Series A tranches. Aleph Zero $2.9M both rows.
- Voltage Finance Y: $2.3M Dec 2021 + $3.4M Feb 2022 one round; $3.4M both rows (consistent with part2).
- Tomo, Notebook Labs, Tenderly, Apro Oracle N: accelerator/incubator/ecosystem rows called separate.
- OpenTrade unsure: a16z CSX $500K may be inside $3.2M seed.
- PoolTogether unsure (PB $3.32M doesn't sum).
- Folks Finance Y (DIB Ventures in $3.2M round raised Feb-Nov 2024).
## Batch 23
- CoinDCX N medium: $2.5M Series A extension 2 months after $3M Series A (tranche rule could say Y, $5.5M unannounced).
- Port3 N: Binance MVB accelerator row vs $3M seed.
- Swarm Y medium: PB swarm.com with different investors - may be a different company.
- Phi B amount $2M.
- Swarm Network Y: PB $1.81M corrected to $3M (Aug 2025 strategic), but a Jan 2025 $3M seed also exists.
- Swan Chain N (Optimism Sep 2024 vs Jul 2024 seed; Odaily source). Note b22 said seed was Jan 2023 as FilSwan.
- Business Age of Empires Y: two PB rows same date; B set to $3M.
- Path, Verida, Dappio unsure but row details suggest Y.
- Etherfuse unsure x2, probably N ($2M F&F pre-seed only in The Block).
- Wasabi Y medium: Alliance pre-seed row 6 weeks before $3M seed (accelerator pattern); PB date/label corrected.
- Cloudburst Y medium: CoinFund seed extension as tranche of $3M seed.
- Scallop: part1 Y (A set to $3M), part4 N - check consistency.
- Coral x2 N: Coral.li (UAE climate tech) is a different company. Magic Square N x3 (strategics separate from seed).
- Sunrise N medium (token sale vs seed; weak evidence). Ignite Tournaments unsure ($1.1M Aug 2021 maybe tranche of $3M).
- Botanix PB corrected to $3M pre-seed.
## Batch 24
- Koywe N medium: YC $0.5M vs $2.5M row, both placeholder date 2023-01-01 (Koywe unsure in b18).
- Gauntlet Y medium (2018 seed only mentioned in passing).
- IronMill, Ledgible unsure: accelerator pattern (Stanford, Engage).
- Ledgible: part3 Y vs part4 unsure; Koywe: part4 N vs part3 unsure - check.
- Home Lending Pal Y medium: corrected to $2.2M pre-Series A; PB $2.97M may be cumulative.
- Yet Another Company N: Aligned Layer $2.6M vs LambdaClass $1M - confirm same company.
- Divergence unsure but identical $2.9M seed same date -> almost certainly Y.
- Kleros N medium: Bpifrance grant ~EUR718k vs PB $2.4M; Dec 2019 row unsourced.
- Swarm Network unsure ($3M Jan seed vs $1.81M Jul 2025) - b23 called Y on related pair with $3M correction. Needs one decision.
- Yet Another Company/Aligned Layer: unsure here vs N in part3.
- Swarm Network Y (part2, Sui via SuiHub accelerator) vs unsure part1 - conflicting.
- PiKNiK, Exponent unsure but exact matches -> very likely duplicates.
- Chaintope Y: Block $1.62M vs PB $2.63M same date (PB maybe cumulative Series A).
- Yet Another Company N again (Aligned Layer identity unconfirmed).
## Batch 25
- CoinDCX Y here vs N in b23 - check consistency. Itheum N high (more Itheum inconsistency).
- Versatus unsure (LBank Mar 2024 vs Dec 2023 $2.3M seed).
- Alvara Y medium: PB $2.4M may be the Mar 2024 public sale amount.
- Brave unsure: two PB A2 rows ($1.5M, $2.5M) look like tranches of the $4.5M 2016 seed.
- Nine Realms unsure but same name/amount/date -> very likely Y.
- SuperFi N medium on thin evidence (ChainCatcher; shared announce date) - b24 Y on another pair with a_amount $2.5M. Check.
- Valiu Y again ($5.25M both rows, consistent with b17).
- Insert Stonks Y: round likely PLN 2.5M (~$0.5M), both rows may overstate as $2.5M (not corrected).
- Hivello Y: $1M pre-seed tranche of $2.5M upsized round; $2.5M both rows.
- Automata N: row B corrected to $1M March seed.
- Billon N (2 parts): Horizon 2020 grant vs NCBiR grant (amount mismatch €0.85-1M vs $1.8M).
- BonusBlock N medium (VNTRS strategic separate blog post). Rangers N (2 parts). Starpower N (ChainCatcher).
- Ethos Y: $1.8M + $2.4M = announced $4.2M seed; both rows $4.2M (Ethos is the merged pair the auto-reject sent to review).
- Canza N: row A (Adaverse) corrected to $3.27M seed 2022-03-03; may duplicate an existing 2022 row.
- Artiox N: PB 2.5 looks like the valuation, not amount.
## Batch 26
- Shield N: a16z CSX $0.5M treated as separate (accelerator pattern).
- Bitkub Y: PB date 2019-09-09 near separate 50M baht pre-Series A.
- Pencils Y: OKX strategic a week before $2.1M seed treated as part of it.
- Volt Protocol vs Volt Games N (different companies).
- Otomato Y medium: Dec 2025 $2M strategic linked to Improbable's May 2026 $2M only via a Dealroom note (not cited).
- Nexio, Helix Labs Y: Movement Labs Move Collective release re-reports amounts (accelerator pattern).
- Voatz Y: $1.67M row as partial close; a_amount $2.2M.
- Coinrule unsure (YC S21 accelerator); HashWorld unsure (Node Capital 3 months later).
- KODA Y medium: Mar $2.25M row as part of Pre-Series A closed May 2024.
- Pluto Vision Labs N medium: earlier $2.2M seed only via ForkLog/The Block.
- Guesser, MakeCents unsure but close amount/date -> probably duplicates.
- Galileo row A corrected to $2M Series A.
- HurricaneSwap N medium: $1M Jun 2021 then "new" $2M+ round (may include first $1M).
- Formless Y medium: Beacon Accelerator Aug 2023 row as part of $2.2M pre-seed (accelerator pattern).
- Pencils Y (2nd pair) rests on Gate Learn article.
- StakeWise N high: a_date corrected 2022-03-02.
- IYK unsure (a16z CSX $500K). Tixologi unsure but near-identical rows.
## Batch 27
- Umoja Y: $2M Jan seed + $2M Mar extension = $4M seed in both rows.
- Monerium Y medium: PB Nov 2018 $2M angel (no investors) vs Jan 2019 seed.
- Football.Fun Y medium: no-amount 6MV row set to $2M seed.
- HashWorld: N ($1M DHVC angel vs $2M pre-A) and unsure (Node Capital).
- Volt Protocol vs PB "Voltz" 191980-81T: Y medium here (PB row is Volt's round under the wrong company) - consistent with b16 finding; PB row company may need fixing.
- Swan Chain unsure (~$850K Optimism Sep 2024 vs $2M Dec 2024) - 3rd different take on Swan Chain.
- Starpower Plug and Play Y medium / Alliance $0.35M unsure; $1.5M Alliance pre-seed complicates.
- Cellula N high (Binance Labs incubation before pre-seed). atrium/Hyy.pe N.
- NAVI Protocol vs NAV Finance N x2 (different companies).
- OpenSea N: YC pre-seed before $2M seed (YC accelerator pattern).
- DeFi.app unsure: Dec 2024 $2M seed vs Feb 2025 extension same valuation (sponsored CoinGape source).
- ITSMYNE Y medium: token raises sum ~$1.97M; Block $1.77M Mar 2022 unsourced.
- AKRU Y medium: PB $1M Series 2 treated as part of $2M raise; b_amount $2M.
- AKRU: part3 Y vs part2 unsure - check.
- WineFi Y: crowdfund part of single GBP1.5m seed; crowdfund row ($1.43M) amount needs manual fix (GBP->USD not converted).
- StakeWise N again (date corrected 2022-03-02).
- Balance: strategic vs seed Y; Techstars pre-seed vs seed N (PB seed may be cumulative incl. Techstars).
## Batch 28
- 0xPass Y medium: Nov 2022 $0.6M pre-seed (Alliance?) as part of $1.8M Sep 2023 pre-seed; $1.8M both rows (accelerator pattern).
- Ink Finance N medium (Alliance pre-seed vs Republic $1.5M seed unclear).
- NuLink Y medium: undisclosed Apr 8 DWF row = May 8 $1.6M strategic.
- Hummingbot unsure but exact match (no credible source).
- Neynar unsure (a16z CSX $0.5M possibly inside $1.9M seed).
- Billon N: Fintech71 row corrected to $100K accelerator stipend.
- Acala Y: $65K = KR1's share of Mar 2020 seed.
- ArcBlock vs Archblock N (different companies). Swarm Network unsure again.
- Inconsistent within b28: 0xPass (Y vs unsure), NuLink (Y vs unsure), Acala (Y vs N - different rows: KR1 seed share vs DeFi Alliance accelerator).
- Param Labs N: Animoca Mar 2024 strategic vs $7M May 2024 round; PB set $7M (b14 called a Param Labs pair Y).
- XOOB Y: $1.4M incubation + $200K pre-seed = $1.6M both rows.
- Hivello Y again ($2.5M both; two closes priced differently).
- Venly N medium (Binance Labs $0.35M pre-seed unconfirmed); Venly unsure in b25.
- YOLOrekt unsure but near-identical investors. Different-company N: CAP/Capx, Olive/OliveX, Castle Finance/Castle, Metaverse X/Metaverse Job Japan, Blockstake/Blocksteam unsure.
## Batch 29
- DeSyn N high ($1.4M Aug 2021 vs Dec 2021 second round) - b18 called DeSyn pairs Y; check.
- CoinSwitch Y medium: PB lists Kunal Shah (only in 2021 Series A) - may be a different round.
- BlockSpan Y medium (PB Mar 2023 vs Jun 2023 release).
- Apparatus/Topl unsure but same ~$1.28M same date -> likely Y.
- B3i Y high here vs N (b21) and unsure (b20) on other pairs - check.
- Streams unsure: PB $1.35M may be $1M round + $0.35M note (would be N).
- Rainbow: seed vs seed Y medium; YC pre-seed vs seed unsure (YC pattern).
- Datai unsure (no overlap, 4 months apart - looks like two rounds).
- RAI Finance N medium.
- Push Protocol Y: PB $1.41M = $750K seed + $660K extended seed; PB corrected to $660K (tranche rule could argue $1.41M); check $750K row exists.
- Vault Y medium: Tachyon accelerator/ConsenSys May 2018 row as part of $1.5M Sep 2018 seed (inference).
- Bling Financial Y medium (dates 3 months apart).
- BounceBit N (Boyaa vs Laser Digital); BounceBit unsure in b21. PoseiSwap N.
- Push/EPNS N on another pair; same PB correction ($660K seed extension) - consistent. Tranche rule alternative: $1.41M.
- Biconomy N: Outlier Base Camp pre-seed vs Eden Block $1.5M seed; date 2021-01-11.
- Beosin N (Surfilter strategic vs Qianhai FoF) - PEdaily summary only.
## Batch 30
- LYNC Y medium: Move Collective re-report treated as same $1.5M pre-seed (accelerator pattern; same as Nexio/Helix).
- HackQuest N (NEAR Base Camp ~$100K vs $1.1M pre-seed); MeMusic unsure (same pattern).
- Magic Square N (Huobi vs Crypto.com 2 weeks apart; possible $4.4M strategic raise).
- Allora unsure but same amount/date (very likely Y). (Allora/Upshot Y high in b13.)
- Chrono.tech, Shelf Network unsure lean N (Shelf PB row = Frontier Innovation Awards prize).
- Epic League N ($1M seed Mar 2022 vs Polygon Ventures strategic Aug 2022).
- Functionland N medium (Filecoin Basecamp accelerator pre-seed inferred separate).
- Leverade unsure but exact match. PiChain/Tenity unsure lean N; PiChain/R2 grant date 2019-09-30.
- Cryption Network vs Cryptio N x2 (different companies).
- Hivello unsure: PB row blends Dec 2023 pre-seed and Feb 2025 Animoca strategic (Hivello Y in b25/b28 on other pairs).
- dHEDGE N: Block Nov 2020 $1.15M was capital into fund managers, not equity - row may not be a funding round.
- Stably 2020 Y medium (Pay It Forward vs Tribe Capital credited). Koywe: pre-seed Y, YC row N.
## Batch 31
- ZeroDev N medium: YC W23 vs a16z CSX $0.5M (two accelerators).
- StakeStone N medium: OKX row date 2024-05-26 may be wrong (announced ~Mar 28 2024).
- XFai: 4 rows likely one undisclosed early round; Kyros/Rarestone Y, AU21 pairs unsure.
- ZeroDev: part2 Y vs part4 N - check.
- Saturn Labs Y medium: YZi EASY Residency Dec 2025 pre-seed as tranche of $800K round; a_amount $800K.
- Datai N medium (MVB S9 accelerator selection vs ChainGPT round).
- EZswap Y medium (dates/round labels differ).
- Folks Finance Y low: Moon Capital unconfirmed in $3.2M round; both rows $3.2M.
- Mythical Games N medium (Modular Capital unconfirmed). Cork Protocol Y medium (a16z accelerator + OrangeDAO same post).
- U2U, DeBox, Native, Elixir Games, De.Fi unsure (strategic/accelerator pairs). BounceBit N.
- Saturn Y (2nd pair): $800K = YZi $500K + Sora $300K angel; both rows $800K.
- Hivello N: Eclipse crowdfunding (token sale) vs Animoca strategic; B corrected strategic 2025-02-10.
- AminoChain N again (a16z CSX Spring 2024 vs Plug and Play pre-seed).
- Star/Aster Protocol unsure but probably one round. Kima Y low (portfolio page only).
## Batch 32 (no-amount pairs)
- Mostly unsure: small single-investor strategic checks with no credible sources.
- DeFiner N medium: per-investor releases (AlphaBit, SNZ), but DeFiLlama says one $1.5M seed - duplicate risk.
- XPLA N x2: per-investor blog posts; could be one rolling strategic round.
- Hyperion Y: Apr row as early leak of Jun 2025 OKX-led strategic (date only on RootData).
- U2U N x2 more (KuCoin vs V3V; V3V vs IDG seed) - all part of $13.8M total; U2U needs one decision across all pairs.
- Beoble Y (Ripple via XRPL Accelerator, inferred). Prosper Y (BIT Mining token purchase vs strategic; paid releases).
- LogisticsX Y medium (Bluewhale Jul 2018 vs ~$3M private round).
- 0xPPL N medium (Pacific Meta Nov 2024 may be late participant in Sep 2024 round).
- Folks Finance unsure x2 (no-amount rows).
- BitmapTech: seed vs OKX strategic Y; seed vs seed extension N (tranche rule could say Y).
- Pencils unsure (Sandy Peng Apr vs OKX May) - probably Y; Pencils Y in b26.
- Monad unsure: Mar 1 no-investor strategic row may be the $225M Paradigm round.
- Carv N x2 high; U2U N (Web3Port vs KuCoin); SuperWorld N (Outlier Base Camp accelerator); ALEX N.
## Batch 33 (no-amount pairs)
- Ambrus Studio unsure (Sep 2024 Series A vs Nov 2024 $10M; could be Y).
- Ledgible N: TTV Feb 2018 vs Engage Mar 2018, DefiLlama says one $1M pre-seed (Ledgible Y/unsure earlier) - check.
- SubDAO unsure x2 (lean Y; CoinCarp only).
- DeFiner N high now (b32 N medium; duplicate risk noted).
- SubDAO (part 2) unsure again; Turbos/Manta N on accelerator vs strategic; Hypetoon, Getaverse N medium (databases-only dates).
- Torram Y: amount set to 710000 on both rows (Draper accelerator money may be separate).
- Blocksmith&Co Y (1st/2nd close of angel round).
- Carv LEIA vs double jump.tokyo N (3 days apart; CB Insights "Series A-III") - check.
- Symbiont Hundsun vs Medici N (DefiLlama: one $15M Series A; CoinDesk separate).
- Folks Finance: 4 pairs, all unsure/N; may be Series A tranches ($3.2M total).
- U2U x2 and Getaverse unsure (combined raises $13.8M / $2.5M; likely tranches).
- Gull Network N; seed amount set to 1.6M from a search-result title only.
- Agents' N calls in part 4 often rest on only one confirmed event.
## Batch 34 (final)
- Contentos N medium (Ontology Global Capital Jun 2018 vs NGC Sep 2018; one source each).
- exaBITS N medium (Stanford vs Berkeley accelerators, 5 days apart; dates unconfirmed) - accelerator rule.
- DeBox DWF vs OKX N medium (check Bitrise row doesn't pair).
- Zeepr unsure; CoinXp unsure (HashFuture may be a partnership, not funding).
- Aevo N medium (Pantera date weakly sourced); Carv Animoca vs Intella X N (node-sale group?); PinGo unsure.
- DLC.Link N medium (CGV may be same seed round); Peaq unsure (Mastercard Start Path row - is it a deal?).
- DeFiner Signum vs Alphabit N medium; DefiLlama groups Signum+Alphabit+SNZ into one ~$1.5M seed -> possible Y (DeFiner flagged repeatedly).

## Priority 2 checks (2026-12-10)
Applied (credible sources):
- Polymarket: PitchBook Series A $29M (2022) and Block Series A $25M (disclosed May 2024) merged as one $25M Series A (company release, Business Wire 2024-05-13; PitchBook's $29M adds the 2020 $4M seed).
- Polymarket: Block's 2024 $55M round (Blockchain Capital) split from the 2025 $150M round (CEO disclosure, Oct 2025).
- Cryptio: Jun 2022 $10M Series A split from the 2025 deal (Tech.eu, Alven); 2025 extension set to $15M (CoinDesk 2025-01-28); PitchBook's EUR 23.97M is the $25M Series A total.
- Chaince Digital Holdings: 2011 $200M and 2014 $50M rounds excluded: raised by the non-crypto predecessor (group-buying e-commerce) before the 2019 digital-asset pivot (SEC 20-F).
- AIKON: $600M "Series 1" (2020) excluded as a data error (no source; press shows $2M 2018 and $10M 2022).
- Infinity Ground: seed amount set to $2M (ChainCatcher, Feb 2025); PitchBook's $17M adds a separate $15M Jul 2025 strategic round led by Awaken Foundation, which is not in either export.
- Gameplay Galaxy: PitchBook's Jun 2024 $13M row is the Aug 2024 $11.17M seed extension ($59M pre-money matches; total funding reported as $24M = $12.8M + ~$11M); it stays on that deal.
Open (kept as is):
- Polymarket: PitchBook Series B $90.95M (2025-02-25) is probably a partial close of the 2025 $150M round (investors match; Form D only via an aggregator) - possible duplicate of the Aug 2025 deal.
- Polymarket: PitchBook Series E $1B led by ICE (2026-04-01) is not supported as new ICE money (ICE's $2B pledge was paid as ~$1B Oct 2025 + $600M Mar 2026); may duplicate the ICE deal or the later round. The 1789 Capital $1B (Sep 2026) is a separate round.
- Genesis Digital Assets: the two $250.57M Alameda rows are real separate tranches (FTX Recovery Trust complaint); an Aug 2021 ~$100M tranche is missing from both exports.
- ChainDD: three separate 2018 rounds (angel, pre-A, Series A) are confirmed, but only a combined >$12M was disclosed; PitchBook's $4M per round is unsourced.
- AIKON: the 2019 $3M seed has no source (may duplicate the 2018 seed).

## Final fix pass (2026-12-10)
- Never-compared Block-only vs PitchBook-only pairs (8-30 days apart), auto-final-v1 rules:
  merged on the AI pre-review (Y): Chia Network seed, GAM3S.GG 2024 raise, Limitless Labs seed,
  River Series A, Sonic Labs Apr 2021 strategic, Linklogis C+ (Standard Chartered); merged by rule
  (unsure/low): DeepSquare, Forte, Wincast. Kept apart (N): MoodMiner seed vs Series A, Sonic Labs
  Mar 2021 strategic vs Apr 2021, Linklogis Oct 2018 Series C vs PitchBook Oct 2018 Series B.
- Linklogis: PitchBook's Nov 2020 $220M Series C is the Oct 2018 Series C, misdated (AVCJ) -> merged.
  Open: PitchBook's Oct 2018 $20.25M Series B may be the 2017 Series B (about RMB200M), misdated.
- GAM3S.GG: Sep 2023 $2M seed and Mar 2024 $2M raise are separate rounds (The National).
- Polymarket: the two 2026 $1B PitchBook rows (Apr, Sep) remain unverified.
- Insert Stonks ($0.55M after correction) stays: a notable investor is on the deal (floor exception).

## Two-year duplicate pass (auto-final-v2, 2026-12-10)
- Final scan rule (d): same company, amounts within 2% (both >= $1M), <= 730 days apart. 214 undecided pairs
  (100 cross-source "final review", 114 same-source "final scan"), all AI pre-reviewed (several re-runs after the
  web-search limit; every pair got at least one search).
- Applied: 124 Match (118 AI Y, 4 rule: cross-source unsure -> Match, plus 2 leftover same-round pairs exposed by
  the merges), 92 Not a match (67 AI N, 25 rule: same-source unsure -> keep apart).
- Cross-source matches remove ~$1.04B counted twice (e.g. Ripple $200M Series C, Chia $61M Series D,
  Chain Reaction $70M, Alliance $50M, Neon Labs $40M, Conflux $35M, Veem $31M, Ondo $20M).
- Sonic Labs 2021-03-02: amount set to $20M (BlockTower stake, Fantom blog); the old $35M verification dated from
  when the row was merged with the Feb 2021 deal.
- Jan-1 PitchBook placeholder dates now give way to The Block's specific announcement date (28 merged deals).
- Voltz / Volt Protocol: a row with a hand-fixed company name no longer joins a company via its website.
- Worth a human look: Tokenize Xchange Series A phase 1/2 (kept apart, arguably one round); CUDOS (rule: kept
  apart); Glow Finance (rule: kept apart; row amount may be misstated); Randamu grant vs pre-seed (rule: merged).
