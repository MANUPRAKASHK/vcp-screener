/**
 * VCP Screener - click a stock name (column A of Daily/Weekly) to load its chart.
 * One-time: run setup() from the Apps Script editor and authorise.
 */
// Choose any password-like text here. Use the SAME text as the GitHub secret SHEET_SECRET.
const SECRET = 'CHANGE-THIS-TO-YOUR-OWN-TEXT';
const RESULT_TABS = ['Daily', 'Weekly'];
const ROWS = 560;

function setup() {
  const ss = SpreadsheetApp.getActive();
  RESULT_TABS.concat(['Dashboard']).forEach(n => { if (!ss.getSheetByName(n)) ss.insertSheet(n); });
  const ch = ss.getSheetByName('Chart') || ss.insertSheet('Chart');
  ch.clear();
  ch.getCharts().forEach(c => ch.removeChart(c));

  ch.getRange('A1').setValue('Symbol (click a name in Daily/Weekly)');
  ch.getRange('B1').setValue('RELIANCE');
  ch.getRange('C1').setFormula('=HYPERLINK("https://in.tradingview.com/chart/?symbol=NSE:"&B1,"Open in TradingView")');
  // Raw OHLCV (A:F) from GOOGLEFINANCE, ~2 years
  ch.getRange('A3').setFormula('=GOOGLEFINANCE("NSE:"&B1,"all",TODAY()-730,TODAY())');
  // Candlestick order required by Sheets: Date, Low, Open, Close, High
  ch.getRange('H3').setFormula('=QUERY(A3:F,"select A, D, B, E, C where A is not null",1)');
  // Close + moving averages block (M:Q)
  ch.getRange('M3:Q3').setValues([['Date', 'Close', 'SMA50', 'SMA150', 'SMA200']]);
  const f = [];
  for (let r = 4; r < 4 + ROWS; r++) {
    const sma = n => `=IF(OR($E${r}="",ROW()-3<${n}),"",AVERAGE(INDEX($E:$E,ROW()-${n - 1}):$E${r}))`;
    f.push([`=IF($A${r}="","",$A${r})`, `=IF($E${r}="","",$E${r})`, sma(50), sma(150), sma(200)]);
  }
  ch.getRange(4, 13, ROWS, 5).setFormulas(f);
  ch.getRange('A:A').setNumberFormat('yyyy-mm-dd');
  ch.getRange('H:H').setNumberFormat('yyyy-mm-dd');
  ch.getRange('M:M').setNumberFormat('yyyy-mm-dd');

  // Charts on the Chart tab and next to each result table
  [['Chart', 2, 20]].concat(RESULT_TABS.map(n => [n, 2, 20])).forEach(([n, row, col]) => {
    const sh = ss.getSheetByName(n);
    sh.getCharts().forEach(c => sh.removeChart(c));
    sh.insertChart(sh.newChart().setChartType(Charts.ChartType.CANDLESTICK)
      .addRange(ch.getRange(3, 8, ROWS, 5)).setNumHeaders(1)
      .setOption('title', 'Candlestick (symbol in Chart!B1)').setOption('legend', {position: 'none'})
      .setOption('width', 900).setOption('height', 380).setPosition(row, col, 0, 0).build());
    sh.insertChart(sh.newChart().setChartType(Charts.ChartType.LINE)
      .addRange(ch.getRange(3, 13, ROWS, 5)).setNumHeaders(1)
      .setOption('title', 'Close with 50 / 150 / 200 SMA').setOption('width', 900).setOption('height', 300)
      .setOption('series', {0: {color: '#111'}, 1: {color: '#2e7d32'}, 2: {color: '#f9a825'}, 3: {color: '#c62828'}})
      .setPosition(row + 20, col, 0, 0).build());
  });
  SpreadsheetApp.getUi().alert('Setup done. Click any stock name in Daily or Weekly.');
}

// Simple trigger: runs automatically on every cell selection (desktop browser).
function onSelectionChange(e) {
  const r = e.range, name = r.getSheet().getName();
  if (RESULT_TABS.indexOf(name) < 0 || r.getColumn() !== 1 || r.getRow() < 2) return;
  const sym = String(r.getValue()).trim();
  if (!sym) return;
  e.source.getSheetByName('Chart').getRange('B1').setValue(sym);
  e.source.toast('Chart loaded: ' + sym + ' (see chart to the right, or the Chart tab)', 'VCP', 3);
}

// Receives scan results from the scanner (Deploy > Web app). No Google Cloud needed.
function doPost(e) {
  const body = JSON.parse(e.postData.contents);
  if (body.secret !== SECRET) return ContentService.createTextOutput('denied');
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  Object.keys(body.tabs).forEach(name => {
    const sh = ss.getSheetByName(name) || ss.insertSheet(name);
    const v = body.tabs[name];
    const w = Math.max.apply(null, v.map(r => r.length));
    sh.getRange(1, 1, Math.max(sh.getMaxRows(), 2), 18).clearContent();
    sh.getRange(1, 1, v.length, w).setValues(v.map(r => r.concat(Array(w - r.length).fill(''))));
    if (name !== 'Dashboard') sh.setFrozenRows(1);
  });
  return ContentService.createTextOutput('ok ' + new Date().toISOString());
}
