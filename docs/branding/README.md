# SPLICE87 brand guide

**SPLICE87. Cut from a different frame.**

SPLICE87 is the identity of this Agent Skill, an autonomous creative studio. The art draws on film perforations, diagonal splices, edge codes, timecode and archival labels. Open `index.html` locally to see the system in light and dark.

## The idea

The mark is a **film fragment**: a piece of stock with a diagonal splice on its leading edge and a straight cut on the trailing edge, perforated along the top and bottom, carrying the frame number **87**. In the wordmark, that fragment is spliced onto the word SPLICE. The symbol is the fragment on its own.

Three executions were explored:

- **A. Spliced fragment** (primary).
- **B. Edge code**: the name printed as key-number edge print between perforations. See `studies/edge-code.svg`.
- **C. Mag-media label**: a cassette spine label with a REC tab. See `studies/mag-label.svg`.

B and C are kept as studies only. Don't use them as logos.

## Usage

| Asset | Use |
|---|---|
| `wordmark.svg` / `wordmark-dark.svg` | Primary logo on light / dark surfaces |
| `symbol.svg` | Default symbol on a darkroom tile. Works on light and dark surfaces |
| `symbol-light.svg` | Symbol on a paper tile |
| `symbol-small.svg` | Optical variant for 16 to 24 px (favicons), without perforations |
| `avatar-512.png`, `avatar-1024.png` (`avatar.svg` source) | GitHub or social avatar. Square and full bleed; the artwork stays inside the circle crop |
| `banner-light.svg/.png`, `banner-dark.svg/.png` | README header, 1280×320 |
| `social-preview.png` (`social-preview.svg` source) | GitHub social preview, 1280×640 |

- **Clear space:** keep a margin around the wordmark at least the height of one perforation row. That is a quarter of the cap height of SPLICE. Around the symbol, keep 1/8 of its width clear.
- **Minimum sizes:** wordmark 96 px wide (24 mm in print). Symbol 32 px. Below 32 px, use `symbol-small.svg` (it works down to 16 px).
- **Colour:** the 87 fragment is always safelight with archive-paper numerals. The word SPLICE is darkroom on light surfaces and archive paper on dark ones.
- Write the name as **SPLICE87** in running text.

### Don'ts

- Don't recolour the fragment, add gradients, glows, neon or glitch effects, or put the mark on busy footage without a solid plate.
- Don't stretch, skew, rotate or outline the mark, and don't change the angle of the splice.
- Don't separate 87 from SPLICE in the wordmark, and don't set the wordmark in another typeface.
- Don't use safelight for long passages of text. Use it once or twice per composition.
- Don't use personal footage, faces or archive material in brand graphics.

## Palette

The colour names come from the film lab. The ratios are WCAG contrast against the stated background.

| Token | Hex | Role | Contrast |
|---|---|---|---|
| `darkroom` | `#15130F` | Dark background; text on light | 15.8:1 on paper |
| `film-base` | `#24211C` | Raised dark surface; sprocket strip on dark | |
| `archive-paper` | `#F1ECE1` | Light background; text on dark; numerals on safelight | 15.8:1 on darkroom, 4.6:1 on safelight |
| `paper-shade` | `#E4DDCF` | Raised light surface | |
| `safelight` | `#BD3D27` | The accent: the fragment, REC marks; text on paper | 4.6:1 on paper |
| `safelight-lit` | `#E0654A` | Accent text on darkroom | 5.4:1 |
| `graphite` | `#6E695F` | Secondary text on paper | 4.6:1 |
| `edge-print` | `#8F897D` | Secondary text on darkroom and film base | 5.3:1, 4.6:1 |
| `cyan-leader` | `#2F6A6C` | Secondary accent and links on paper | 5.2:1 |
| `cyan-leader-lit` | `#4B8A8C` | Secondary accent on darkroom | 4.7:1 |
| `splice-tape` | `#D9A441` | Rare highlight, on dark surfaces only | 8.3:1 on darkroom |

`tokens.css` defines these colours as CSS custom properties (`--s87-*`). It also defines semantic tokens (`--s87-bg`, `--s87-text`, `--s87-accent`, …) that switch for dark mode. `tokens.json` holds the same values for tools. The SPLICE87 Studio visual catalogue inherits both files.

## Type

| Role | Typeface | Weights |
|---|---|---|
| Display: wordmark, titles, uppercase with +0.035em tracking | Barlow Condensed | Bold 700, SemiBold 600 |
| Text | Barlow | Regular 400 |
| Timecode, edge codes, labels: uppercase with +0.08em tracking | IBM Plex Mono | Regular 400, Medium 500 |

All three typefaces are under the **SIL Open Font License 1.1**. The unmodified files come from the official [google/fonts](https://github.com/google/fonts) repository. Each family's licence is kept next to its files: `fonts/barlow/OFL.txt` (The Barlow Project Authors) and `fonts/ibm-plex-mono/OFL.txt` (IBM Corp., Reserved Font Name "Plex"). Only the weights in use are included.

## Motifs

`motifs/` contains four reusable graphics:

- `sprocket-strip.svg`: a perforated film edge, for borders and dividers.
- `splice-diagonal.svg`: two stocks joined on the diagonal under tape.
- `edge-code-label.svg`: an archival reel label with key number and timecode.
- `frame-counter-87.svg`: a footage counter reading `0087+00`.

Use them as quiet structure, not decoration. One motif per composition is usually enough.

## Files and sources

- Logo, banner and motif SVGs at the top level and in `motifs/` and `studies/` have their **text outlined as paths**. They need no fonts.
- `source/` holds the same artwork with **live text**, which loads the fonts from `../fonts`, for editing. `source/build.py` regenerates every SVG. It needs `fontTools`: `python3 source/build.py docs/branding`.
- To render the PNGs, use headless Chrome at the exact size, for example:
  `"Google Chrome" --headless --hide-scrollbars --window-size=1280,640 --screenshot=social-preview.png social-preview.svg`.
- `index.html` is the identity showcase. It is a single static page with a light/dark toggle and loads local files only.

## Licence

The SPLICE87 artwork is part of this repository and is MIT licensed with it. The fonts remain under the SIL OFL 1.1. The SPLICE87 name identifies this project.
