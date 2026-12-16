# AI Conversion

The rule engine guesses a page's structure from geometry. On designed reports it sometimes guesses wrong: a heading glued to the tiles above it, a table's header row left outside the table, a chart that stays put when the table above it grows. The **AI Conversion** step lets a vision model running on your computer look at the page and say what its parts are. You check the result, and the Word document is then built from it.

## What runs where

- The model runs locally through [Ollama](https://ollama.com). Page images and text are not sent to an online service, and no API key is needed.
- The model only finds **layout regions**: a type and a box for each region (title, heading, text, list, table, chart, figure, card, tile, header, footer).
- Everything else comes from the extraction, as with the rule engine: the text, fonts, sizes, colours, positions and graphics. Which text goes in which region, a table's rows and columns, and which parts sit side by side are worked out in code.
- The model never retypes text or numbers, so it cannot change them.
- The page image the model sees is regenerated from the extraction, never from the original PDF.

## Using it

1. Open **AI Conversion** (after Word Export).
2. **Local model**: check that Ollama is running. The recommended model is `qwen3-vl:30b-a3b-instruct`; only models that can read images can be chosen.
3. **Pages**: tick the pages to analyse (by default, the page you are looking at) and press **Analyze**.
   - On a CPU a page takes about 2–3 minutes; the first page also loads the model.
   - Progress is shown per page: reading the page, then writing regions.
   - You can review finished pages while the others run, and **Stop** at any time.
   - A page that was already analysed with the same image and model is not sent to the model again (use **Analyze again** to force it).
4. **Review**: the page shows the regions in colour, and the right-hand panel shows the Word structure built from them (text, tables with their size and heading rows, charts, columns). Hover over an item to see it on the page. "Check these" lists text that no region covers.
   - Click a region to select it. Drag to move it, or drag its corner to resize it.
   - Change a region's type with the type menu. Delete it with the bin button or the Delete key.
   - **Draw** adds a region: pick its type, then drag on the page. You can lay out a page by hand without the model.
   - **Save corrections** stores your regions, and the structure updates immediately (the model is not asked again).
   - **AI regions** returns to the model's regions.
5. **Build with AI structure** writes the Word document. Pages with regions are laid out from them; the other pages by the rule engine.
   - Word Export shows which engine built the document. **Use rules** and **Use AI structure** switch between them.
   - Template Mapping, fill and Preview use whichever document was built last.

## Tips

- If two cards sit side by side, give each card's content its own regions (a heading, then a table). They become columns automatically.
- Mark a chart's values and axis labels as part of the **Chart** region. The chart then moves with the text and tables above it, for example when a table is filled with more rows.
- Grids of label/value cells are **tables**. Their rows and columns come from the drawn cell borders and fills.
- Header and footer regions are ignored. Running headers and footers are placed by the rule engine as Word headers and footers.

## Files

Each analysed page is stored in `backend/data/<document>/ai/`:
- `page-N.json`: the model's answer, its regions, your corrections and timings;
- `page-N.png`: the image the model was given.

The regions are kept when the document is extracted again.
