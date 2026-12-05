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

test('reviewed links replace unrelated documents and blocked modules never guess', () => {
  const ipr = reportingModuleOverrides.get('eba_pay-4.2');
  const actual = {name:'Pagos instantáneos', sourceUrl:ipr+'/', files:[{url:'https://www.bde.es/SEPA_IPR_Cuadres.pdf'}]};
  const items = [
    {name:'Pagos instantáneos (eba_PAY-4.2)', status:'vigente', entryPoints:[]},
    {name:'Planes de financiación (FP_4.2)', status:'vigente', entryPoints:[]},
    {id:'remuneraci_n_circular_3_2008_actualizada_a_circular_4_2011', name:'Remuneración (Circular 3/2008 actualizada a Circular 4/2011)',status:'no-vigente', entryPoints:[]},
  ];
  const misleading = {...finrep, name:'Remuneración y planes de financiación'};
  attachReportingFiles(items, [misleading, actual]);
  assert.equal(items[0].reportingModuleUrl,actual.sourceUrl);
  assert.deepEqual(items.slice(1).map(t=>t.reportingFiles),[[],[]]);
});

test('liquidity reporting index includes both EFC norms and refuses a redirected state', async () => {
  const url = reportingModuleOverrides.get('efc_liq_1.0');
  const visited = [];
  let redirect = false;
  let current;
  const page = {
    goto: async (target) => {
      visited.push(target);
      current = redirect ? 'https://www.bde.es/unrelated/' : target;
    },
    waitForTimeout: async () => {},
    evaluate: async () => {
      const match = /norma-(22|23)/.exec(visited.at(-1));
      assert.ok(match);
      const norm = match[1];
      return { name:'Norma '+norm, files:[{ label:'Cuadres', url:`https://www.bde.es/efc-${norm}.pdf` }], sourceUrl:current };
    },
  };
  const module = await scrapeReportingModule(page,url,'EFC','establecimientos');
  assert.equal(visited.length,2);
  assert.equal(module.sourceUrl,url+'/');
  assert.deepEqual(module.files.map(f=>f.label),['Norma 22: Cuadres','Norma 23: Cuadres']);
  redirect = true;
  assert.equal(await scrapeReportingModule(page,url,'EFC','establecimientos'),null);
});
