const { test } = require('node:test');
const assert = require('node:assert/strict');
const { applyReportingContent } = require('../src/reportingContent');
const { attachReportingFiles } = require('../src/attachReportingFiles');
const { auditReporting } = require('../src/auditReporting');
const catalog = require('../data/taxonomies.json');

const resource = {
  url: 'https://www.bde.es/f/book.pdf', label: 'Cuadres', contentLength: 123,
  lastModified: 'Mon, 23 Mar 2026 07:15:47 GMT',
};
function fixture(codes, editions = []) {
  const page = { sourceUrl: 'https://www.bde.es/wbe/reports', files: [resource] };
  const t = { name: 'Informe (DEMO_4.2)', entryPoints: [{ url: 'a' }, { url: 'b' }], reportingFiles: [resource] };
  const index = {
    entries: { a: ['R_00.01', 'R_06.00.A', 'R_06.00.B'], b: ['R_00.01', 'R_06.01'] },
    documents: { [resource.url]: { ...resource, codes, editions } },
  };
  return { page, t, index };
}

test('a shared cover never determines a module, suffixes preserve numeric boundaries', () => {
  const { t, index } = fixture(['R_00.01']);
  applyReportingContent([t], [], () => false, index);
  assert.equal(t.reportingFiles[0].contentReview, 'ambiguous');
  assert.equal(t.reportingFiles[0].entryPointUrls, undefined);
  const second = fixture(['R_00.01', 'R_06.00']);
  applyReportingContent([second.t], [], () => false, second.index);
  assert.deepEqual(second.t.reportingFiles[0].entryPointUrls, ['a']);
  assert.deepEqual(second.t.reportingFiles[0].matchedStateCodes, ['R_06.00']);
  assert.equal(resource.entryPointUrls, undefined);
});

test('wrong edition, pinned scope and changed revision do not silently reassign a file', () => {
  const { t, index } = fixture(['R_06.01'], ['demo-3.5']);
  applyReportingContent([t], [], () => false, index);
  assert.equal(t.reportingFiles[0].contentReview, 'edition');
  index.documents[resource.url].editions = ['demo-4.2'];
  t.reportingFiles = [{ ...resource, entryPointUrls: ['a'] }];
  applyReportingContent([t], [], () => true, index);
  assert.equal(t.reportingFiles[0].contentReview, 'scope');
  assert.deepEqual(t.reportingFiles[0].entryPointUrls, ['a']);
  t.reportingFiles = [{ ...resource, contentLength: 456 }];
  applyReportingContent([t], [], () => false, index);
  assert.equal(t.reportingFiles[0].matchedStateCodes, undefined);
});

test('only an unambiguous edition with supporting states can recover an unassigned file', () => {
  const { page, t, index } = fixture(['R_06.01']);
  t.reportingFiles = [];
  applyReportingContent([t], [page], () => false, index);
  assert.deepEqual(t.reportingFiles, []);
  index.documents[resource.url].editions = ['demo-4.2'];
  applyReportingContent([t], [page], () => true, index);
  assert.deepEqual(t.reportingFiles, []);
  applyReportingContent([t, structuredClone(t)], [page], () => false, index);
  assert.deepEqual(t.reportingFiles, []);
  applyReportingContent([t], [page], () => false, index);
  assert.equal(t.reportingFiles[0].sourcePageUrl, page.sourceUrl);
  assert.deepEqual(t.reportingFiles[0].entryPointUrls, ['b']);
});

test('real FI 151 tables and REM frequency documents resolve against the presentation index', () => {
  const cards = structuredClone(catalog.taxonomies.filter(t =>
    /\((reservados_t_2026_03|REM-4.2)\)/i.test(t.name)));
  attachReportingFiles(cards, catalog.reportingModules);
  const fi = cards.find(t => t.name.includes('reservados_t'));
  const book = fi.reportingFiles.find(f => f.url.endsWith('Informacion_a_remitir.xlsx'));
  assert.ok(book.matchedStateCodes.includes('FI_151-1'));
  assert.ok(book.matchedStateCodes.includes('FI_151-2'));
  assert.ok(book.entryPointUrls.some(url => url.endsWith('/fi_t12.xsd')));
  const rem = cards.find(t => t.name.includes('REM-4.2'));
  const report = auditReporting([rem]);
  assert.equal(report.entryPointsWithContentEvidence, 6);
  assert.equal(report.documentsWithContentEvidence, 5);
  assert.deepEqual(report.contentReviews, []);
});

test('one page supplies two different COREP editions without lending them to other XSDs', () => {
  const page = catalog.reportingModules.find(m => m.sourceUrl.includes('comunicacion-perdidas-resultados'));
  const [current, historical] = ['4.2', '4.0'].map(version => structuredClone(
    catalog.taxonomies.find(t => t.name.includes('(EBA_COREP_' + version + ')'))));
  attachReportingFiles([current, historical], [page]);
  assert.equal(current.reportingFiles.length, 1);
  assert.ok(current.reportingFiles[0].url.endsWith('.xlsx'));
  assert.equal(historical.reportingFiles.length, 2);
  assert.ok(historical.reportingFiles.every(f => f.url.endsWith('.pdf')));
  for (const card of [current, historical]) {
    for (const file of card.reportingFiles) {
      assert.deepEqual(file.matchedStateCodes, ['C_15.00']);
      assert.deepEqual(file.entryPointUrls, [card.entryPoints.find(e => e.url.endsWith('/solv_iii.xsd')).url]);
    }
  }
  const changed = structuredClone(page);
  for (const f of changed.files) f.lastModified = 'Mon, 14 Dec 2026 10:00:00 GMT';
  attachReportingFiles([current, historical], [changed]);
  assert.deepEqual(current.reportingFiles, []);
  assert.deepEqual(historical.reportingFiles, []);
});

test('a partial COREP scrape cannot use the shared cover to recover an unrelated workbook', () => {
  const page = catalog.reportingModules.find(m => m.sourceUrl.includes('comunicacion-perdidas-resultados'));
  const current = structuredClone(catalog.taxonomies.find(t => t.name.includes('(EBA_COREP_4.2)')));
  current.entryPoints = current.entryPoints.filter(e => e.url.endsWith('/solv_lr.xsd'));
  attachReportingFiles([current], [page]);
  assert.deepEqual(current.reportingFiles, []);
});
