const assert = require('node:assert/strict');
const { test } = require('node:test');
const { attachReportingFiles, reportingModuleOverrides } = require('../src/attachReportingFiles');
const { scrapeReportingModule } = require('../src/reportingModules');

const index = reportingModuleOverrides.get('es-be-ecm');
const finrep = { name: 'Información financiera en base consolidada FINREP', sourceUrl: 'https://www.bde.es/informacion-financiera-base-consolidada-finrep/', files: [{url:'https://www.bde.es/finrep.pdf'}] };
const tax = () => ({ name: 'Información financiera de establecimientos de cambio de moneda (es-be-ecm)', status: 'vigente', entryPoints: [] });

test('ECM never falls back to FINREP if official reporting pages are missing', () => {
  const item = tax();
  attachReportingFiles([item], [finrep]);
  assert.deepEqual(item.reportingFiles, []);
  assert.equal(item.reportingModuleUrl, undefined);
});

test('ECM reads official PDFs from its state sheets and links to the index', async () => {
  const sheets = new Map([
    [index + '/', [ ['Estado I', 'estado_i.html'], ['Estado II', 'estado_ii.html'], ['Otra ficha', 'otra-ficha.html'] ]],
    [index + '/estado_i.html', [ ['Impreso versión PDF', '/web/estado-i.pdf'] ]],
    [index + '/estado_ii.html', [ ['Impreso versión Excel', '/web/estado-ii.xls'] ]],
    [index + '/otra-ficha.html', [ ['Documento ajeno', '/web/otro.pdf'] ]],
  ]);
  let url;
  const page = {
    goto: async (target) => { url = target.replace(/\.html\/$/, '.html'); },
    waitForTimeout: async () => {},
    evaluate: async (callback, args) => {
      const pairs = sheets.get(url);
      assert.ok(pairs, url);
      const oldDocument = global.document, oldWindow = global.window;
      global.window = { location: { href: url } };
      global.document = {
        querySelector: () => ({ textContent: url.endsWith('estado_i.html') ? 'Estado I' : 'Información financiera y contable' }),
        querySelectorAll: (selector) => selector === 'a[href]'
          ? pairs.map(([textContent, href]) => ({ textContent, getAttribute: () => href }))
          : [],
      };
      try { return callback(args); }
      finally { global.document = oldDocument; global.window = oldWindow; }
    },
  };
  const module = await scrapeReportingModule(page, index, 'ECM', 'Entidades de crédito');
  const item = tax();
  attachReportingFiles([item], [finrep, module]);
  assert.equal(item.reportingModuleUrl, index + '/');
  assert.deepEqual(item.reportingFiles.map(f => f.url), [
    'https://www.bde.es/web/estado-i.pdf', 'https://www.bde.es/web/estado-ii.xls',
  ]);
  assert.match(item.reportingFiles[0].label, /^Estado I:/);
});
