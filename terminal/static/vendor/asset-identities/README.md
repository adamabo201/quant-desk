# Asset identity tiles

Bundled as data modules beside this file (`icons.js`, `company-glyphs.js`), imported by `terminal/static/asset-identities.js`, with no remote image requests, tracking or dependency. The stylesheet is `terminal/static/asset-identities.css`.

Every asset gets one tile, drawn at 32 x 32 and shown at 28 px (32 px on the Desk's position row): round for a company or coin, rounded-square for a fund. A hairline grey ring keeps a black or white tile visible on the dark and the light theme.

## Companies (`company-glyphs.js`, `company-manifest.json`)

`build_company_glyphs.py` regenerates both files from two pinned Simple Icons commits (CC0-1.0, `LICENSE-simple-icons.md`): pin A `d4e6ba93e48f178898707f0145ec285f28b64b38` (newest vetted) and pin B `3fd92a7d0656c3d780bccdf7b5a3e9b9991dd6e5` (v13.21.0, 2024-12-15), which still carries brands Simple Icons has since removed (Amazon, Walmart, Oracle, Adobe, Salesforce, T-Mobile). A brand comes from pin A when it is there. Downloads go to a fresh temp directory and are treated as untrusted: the script accepts one `<path d>` in a 24 x 24 viewBox whose data holds only path commands and numbers, and keeps just that data, its bounding box and the brand hex Simple Icons publishes. The manifest records each exact URL, pin and SHA-256. Run `python -I terminal/static/vendor/asset-identities/build_company_glyphs.py`; the output must show no diff unless a pin or the table changed.

The tile is the brand colour with the mark in white (near-black when white would fall under 3:1), centred and sized to the circle. Tests hold the contrast. Covered: 55 marks for 56 symbols (the table in the script). Microsoft is drawn in code (four squares in its four colours on white, after the public-domain geometry of [Microsoft logo (2012).svg](https://commons.wikimedia.org/wiki/File:Microsoft_logo_(2012).svg)), symbol only. The Google mark identifies Alphabet for GOOG and GOOGL, not a share class. These copyright statements grant no trademark rights; marks identify the referenced companies only and imply no affiliation or endorsement.

A stock with no mark in either pin (JPMorgan, Disney, IBM, Home Depot and most other US large caps: Simple Icons does not carry them) gets the plain ticker tile below. Do not substitute a similarly named brand.

## Funds (`ISSUER_TILES` and the fund table in `asset-identities.js`)

A fund is not a company. Its tile is the issuer's colour with a stroked issuer monogram (SP State Street SPDR, iS iShares, V Vanguard, IN Invesco, VE VanEck, PS ProShares, US USCF, F Fidelity, G Grayscale) and, where one is honest, a small white badge for the exposure (equity bars, bond %, metal bar, oil drop, power bolt, chip, health cross, house, globe, dollar, pulse, bitcoin). The monograms and badges are original geometry drawn for this project (paths, no font, no third-party artwork). Tile colours are chosen for recognition and 4.5:1 contrast with the white monogram; they are not official brand values. The label says `<issuer> issuer identity for <ticker>; not a fund-specific logo`; SPY, QQQ, GLD and UUP keep their instrument and exposure names (`kind: underlying`, "original illustration, not an official logo"). No issuer wordmark is used any more (the Vanguard and iShares Wikimedia wordmarks and the four earlier exposure badges were removed).

## Coins (`icons.js`)

Twenty cryptocurrency marks from [spothq/cryptocurrency-icons](https://github.com/spothq/cryptocurrency-icons) at immutable commit `1a63530be6e374711a8554f31b17e4cb92c25fa5`, `svg/color/`, CC0-1.0 (`LICENSE-cryptocurrency-icons.md`; sources and hashes in `manifest.json`). BTC, ETH, SOL, XRP, DOGE, LTC, LINK, AVAX, ADA, AAVE, BAT, BCH, DOT, FIL, GRT, UNI, XTZ, YFI, CRV, SUSHI; known USD/USDT pair aliases normalize to the base. Local adaptations: XML metadata, editor attributes, global IDs, styles and filters removed, internal `use` expanded, width and height moved to the stylesheet. SHIB, SKY (Sky/Maker), TRUMP, BONK, PEPE and ARB have no verified local logo; the source pack's `SKY` is Skycoin and is excluded.

## Unknown symbols

A plain upper-case ticker of one to five letters with no tile in this bundle shows a muted grey tile of its first two letters, drawn by the stylesheet from the design tokens, labelled `<ticker>; verified logo unavailable`. It is never a brand colour and never given an identity: the rule stays "no initials posing as a brand", met by styling that is obviously generic (grey, no mark) and by the label. Anything else (contract tickers, empty input) shows no tile.

## Passive content

No script, event attribute, `foreignObject`, external reference, image, text element, style, id or `url()` appears in any tile; `asset-identities-test.mjs` checks every bundled and generated tile.
