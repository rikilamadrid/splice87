# Cold Splice

**SPLICE87**
*Cut from a different frame.*

Cold Splice takes its forms from a cut strip of film. The custom wordmark uses straight edges and rounded corners, with a copper splice between the letters and numerals. The compact mark reduces the cut to four pieces and one diagonal. Carbon, archive paper and copper give the artwork a distinct ground without competing with the film.

## Use the artwork

| Asset | Use |
| --- | --- |
| `wordmark.svg` and `wordmark-dark.svg` | Wordmark with a paper or carbon ground |
| `symbol.svg` and `symbol-light.svg` | Compact mark on carbon or paper, 32 px and up |
| `symbol-small.svg` | Compact mark for favicons and 16–24 px slots |
| `avatar-512.png` and `avatar-1024.png` | Square and circular crops |
| `banner-light.svg` and `banner-dark.svg` | 1280 × 320 repository banner, also available as PNG |
| `social-preview.png` | 1280 × 640 social preview, with editable SVG source |
| `motifs/` | Diagonal seam, perforated border, edge label and frame counter |

Give the wordmark room on a solid ground. Use one seam or film edge per composition and keep artwork away from controls and captions. Write **SPLICE87** in prose and preserve lowercase command names and paths.

## Type and colour

| Role | System family | Bundled fallback |
| --- | --- | --- |
| Titles and body | Helvetica Neue | Barlow Condensed for headings, Barlow for body |
| Dates, shot IDs and timecode | Menlo | IBM Plex Mono |
| Wordmark and compact mark | Original SVG paths | — |

Carbon `#171614` and archive paper `#F2E8D9` are the primary grounds. Copper `#D78E67` works on carbon. Deep copper `#94482F` serves links and accents on paper. Use film base `#30261F` and paper shade `#EDE3D7` for raised surfaces.

Use the semantic roles in [tokens.css](tokens.css) for interface surfaces, readable text and accents. [tokens.json](tokens.json) exposes the same palette to generators. Review layouts should put the title, playable picture and approval state ahead of ornament. See the [light and dark showcase](index.html).

## Edit and export

The approved dark wordmark, dark banner, social artwork and compact mark are in [source/](source/). The logos are drawn as editable paths. Banner and social copy remains live SVG text. Regenerate the standard SVG variants from the repository root with:

```sh
python3 docs/branding/source/build.py docs/branding
```

Export the banners and social preview at their SVG dimensions and `avatar.svg` at 512 and 1024 px using an SVG renderer. The art is MIT licensed with this repository. Bundled Barlow and IBM Plex Mono retain the SIL Open Font License 1.1 in their [font folders](fonts/).
