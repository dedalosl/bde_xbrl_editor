const assert = require('node:assert/strict');
const { test } = require('node:test');
const { attachReportingFiles } = require('../src/attachReportingFiles');
const { auditReporting } = require('../src/auditReporting');
const { discoverModulePageUrls, scrapeReportingModule } = require('../src/reportingModules');
const catalog = require('../data/taxonomies.json');

const card = code => structuredClone(catalog.taxonomies.find(t => t.name.toLowerCase().includes('(' + code + ')')));
const urls = files => files.map(f => f.url);

test('audit distinguishes an absent page from a wholly undocumented taxonomy', () => {
  const item = card('eba_corep_4.2');
  const pages = catalog.reportingModules.filter(m => !m.sourceUrl.includes('informacion-ratio-apalancamiento'));
  const missing = card('ipu_4.2');
  attachReportingFiles([item, missing], pages);
  const report = auditReporting([item, missing]);
  assert.equal(report.withDocuments, 1);
  assert.equal(report.missing[0].name, missing.name);
  assert.deepEqual(report.partial[0].uncovered, urls(item.entryPoints).filter(url => url.endsWith('/solv_lr.xsd')));
});

test('COREP assigns all seven XSDs independently, including ALM and LCRDA', () => {
  const item = card('eba_corep_4.2');
  const pages = [...catalog.reportingModules].reverse();
  attachReportingFiles([item], pages);
  const files = item.reportingFiles;
  assert.equal(new Set(urls(files)).size, 24);
  assert.equal(new Set(files.map(f => f.sourcePageUrl)).size, 8);
  assert.deepEqual(new Set(files.flatMap(f => f.entryPointUrls)), new Set(urls(item.entryPoints)));
  assert.equal(files.filter(f => f.entryPointUrls[0].endsWith('/solv_alm.xsd')).length, 4);
  assert.equal(files.filter(f => f.entryPointUrls[0].endsWith('/solv_lcrda.xsd')).length, 4);
  attachReportingFiles([item], pages);
  assert.deepEqual(item.reportingFiles, files);
});

test('the XSD still identifies a renamed card and a partial scrape keeps just its own files', () => {
  const item = card('eba_corep_4.2');
  item.name = 'Nueva ficha';
  item.entryPoints = item.entryPoints.filter(ep => ep.url.endsWith('/solv_lr.xsd'));
  const lr = catalog.reportingModules.find(m => m.sourceUrl.includes('informacion-ratio-apalancamiento'));
  attachReportingFiles([item], [lr]);
  assert.equal(item.reportingFiles.length, 3);
  assert.ok(item.reportingFiles.every(f => f.label.startsWith('SOLV_LR: ')));
  attachReportingFiles([item], []);
  assert.deepEqual(item.reportingFiles, []);
  assert.equal(item.reportingModuleUrl, undefined);
});

test('wrong edition, status and lookalike domains cannot supply a reviewed key', () => {
  for (const change of [
    t => { t.status = 'no-vigente'; },
    t => { t.entryPoints.forEach(e => { e.url = e.url.replace('/4.2/', '/4.0/'); }); },
    t => { t.entryPoints.forEach(e => { e.url = e.url.replace('www.bde.es', 'www.bde.es.invalid'); }); },
  ]) {
    const item = card('eba_corep_4.2');
    change(item);
    attachReportingFiles([item], catalog.reportingModules);
    assert.deepEqual(item.reportingFiles, []);
  }
});

test('REM frequency sheets cover six XSDs without importing 3.5 or 3.2.2 validations', () => {
  const current = card('rem-4.2'), historic = card('rem_3.2.2');
  attachReportingFiles([current, historic], catalog.reportingModules);
  assert.equal(current.reportingFiles.length, 5);
  assert.ok(current.reportingFiles.every(f => /frecuencia/i.test(f.label)));
  assert.equal(new Set(current.reportingFiles.flatMap(f => f.entryPointUrls)).size, 6);
  assert.equal(historic.reportingFiles.length, 8);
  assert.ok(historic.reportingFiles.every(f => /_(RC|FIN)\.pdf$/.test(f.url)));
});

test('one historical workbook per edition, with no fallback if the revision changes', () => {
  const pages = structuredClone(catalog.reportingModules);
  for (const [code, period] of [
    ['finrep_ind_2021-06', 'junio 2021'],
    ['reservados_m_2022_01', 'enero 2022'],
    ['reservados_t_2022-03', 'marzo 2022'],
  ]) {
    const item = card(code);
    attachReportingFiles([item], pages);
    assert.equal(item.reportingFiles.length, 1);
    const [file] = item.reportingFiles;
    assert.ok(file.label.includes(period));
    const page = pages.find(p => p.sourceUrl === file.sourcePageUrl);
    assert.match(page.sourceUrl, /historico-circular-4-2017/);
    page.files.find(f => f.url === file.url).contentLength++;
    attachReportingFiles([item], pages);
    assert.deepEqual(item.reportingFiles, []);
  }
});

test('ECAP files stay separate from the credit institution capital module', () => {
  const ecap = card('ec_tas_ecm_2024-12'), ec = card('ec_2024-03');
  attachReportingFiles([ecap, ec], catalog.reportingModules);
  assert.equal(ecap.reportingFiles.length, 2);
  assert.ok(ecap.reportingFiles.every(f => f.url.includes('/ECAP_')));
  assert.equal(ec.reportingFiles.length, 3);
  assert.ok(ec.reportingFiles.every(f => f.url.includes('/EC_')));
});

test('discovery preserves .html pages and ignores links outside the official subtree', async () => {
  const index = 'https://www.bde.es/wbe/es/example';
  const visits = [];
  const page = {
    goto: async url => visits.push(url), waitForTimeout: async () => {},
    evaluate: async () => ({
      pageUrl: visits.at(-1), h1: 'Estado',
      fileLinks: visits.length === 1 ? [] : [{label: 'PDF'}],
      childLinks: [index + '/page.html', index + '-other/page.html',
        'https://www.bde.es.invalid/wbe/es/example/page.html'].map(href => ({href})),
    }),
  };
  await discoverModulePageUrls(page, index);
  assert.deepEqual(visits, [index + '/', index + '/page.html']);
});

test('a redirected reviewed page cannot contribute another module’s downloads', async () => {
  const page = {
    goto: async () => {}, waitForTimeout: async () => {},
    evaluate: async () => ({sourceUrl:'https://www.bde.es/other/', name:'Other',
      files:[{url:'https://www.bde.es/not-this-module.pdf', label:'PDF'}]}),
  };
  const result = await scrapeReportingModule(page, card('ec_tas_ecm_2024-12').reportingModuleUrl, 'ECAP', 'ECM');
  assert.equal(result, null);
});
