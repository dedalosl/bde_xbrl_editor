const assert = require('node:assert/strict');
const { test } = require('node:test');
const { attachReportingFiles, reportingModuleOverrides } = require('../src/attachReportingFiles');
const reviewed = require('../data/reportingEditionFiles.json');
const tax = (name, family) => ({
  id: name, name, status: 'vigente',
  entryPoints: [{ url: 'http://www.bde.es/es/fr/xbrl/fws/ebacrr_' + family + '/4.4/mod/test.xsd' }],
});
const documents = (edition) => reviewed[edition].map(file => ({ ...file, label: file.url.split('/').pop() }));
const resolution = {
  sourceUrl: reportingModuleOverrides.get('resol-4.4') + '/',
  name: 'Resolución EBA',
  files: [...documents('resol-4.2'), ...documents('resol-4.4'), {url:'https://www.bde.es/shared.pdf'}],
};
const payments = {
  sourceUrl: reportingModuleOverrides.get('eba_pay-4.2') + '/',
  name: 'Reglamento de Ejecución de la Comisión',
  files: [{url:'https://www.bde.es/SEPA_IPR_Cuadres.pdf'}],
};
const solvency = {
  sourceUrl: reportingModuleOverrides.get('efc_ac_1.0') + '/',
  name:'Solvencia y adecuación de capital de los establecimientos financieros de crédito',
  files:[{url:'https://www.bde.es/capital.pdf'}],
};
const remScope = require('../data/reportingScopes.json')['rem_3.2.2'];
const rmhe = remScope.pages.find(page => page.entryPoints.includes('solv_rmhe'));
const remuneration = {
  sourceUrl: rmhe.url,
  name:'Remuneración de las personas con alta remuneración',
  files:[...rmhe.files.map(file=>({...file,label:'Cuadres'})), {url:'https://www.bde.es/unversioned.xlsx'}],
};

test('RESOL editions get only documents naming that edition, never SEPA', () => {
  const cases = [tax('Estados Resolución (RESOL-4.2)','res'), tax('Estados Resolución (RESOL-4.4)','res')];
  attachReportingFiles(cases,[payments,resolution]);
  assert.deepEqual(cases.map(t=>t.reportingFiles.map(f=>f.url)),['resol-4.2','resol-4.4'].map(k=>documents(k).map(f=>f.url)));
  assert.ok(cases.every(t=>t.reportingModuleUrl===resolution.sourceUrl));
  attachReportingFiles(cases,[payments]);
  assert.ok(cases.every(t=>t.reportingFiles.length===0 && !t.reportingModuleUrl));
});

test('historic REM 3.0.1 and EBA RES 3.2.1 do not inherit modern or unrelated files', () => {
  const cases = [tax('Remuneración (REM_3.0.1)','rem'),tax('Resolución (EBA_RES_3.2.1)','res')];
  attachReportingFiles(cases,[solvency,remuneration,resolution]);
  assert.deepEqual(cases.map(t=>t.reportingFiles),[[],[]]);
});

test('REM 3.2.2 only receives the confirmed PDFs when only SOLV_RMHE is available', () => {
  const item=tax('Remuneración (REM_3.2.2)','rem');
  item.status = 'no-vigente';
  item.entryPoints = [{url:'http://www.bde.es/es/fr/xbrl/fws/ebacrr_rem/gl-2022-06/2022-09-30/mod/solv_rmhe.xsd'}];
  attachReportingFiles([item],[solvency,remuneration]);
  assert.deepEqual(item.reportingFiles.map(f=>f.url),rmhe.files.map(f=>f.url));
  assert.ok(item.reportingFiles.every(f=>f.label.startsWith('SOLV_RMHE: ')));
});

test('reused URLs and missing document metadata require review again', () => {
  const item=tax('Estados Resolución (RESOL-4.4)','res');
  const [book]=documents('resol-4.4');
  const set=file=>attachReportingFiles([item],[payments,{...resolution,files:[file]}]);
  set({...book,contentLength:book.contentLength+1}); assert.equal(item.reportingFiles.length,0);
  set({...book,lastModified:undefined}); assert.equal(item.reportingFiles.length,0);
  set({...book,lastModified:new Date(Date.parse(book.lastModified)+3000).toUTCString()}); assert.equal(item.reportingFiles.length,0);
  set({...book,lastModified:new Date(Date.parse(book.lastModified)+1000).toUTCString()}); assert.equal(item.reportingFiles.length,1);
});

test('future RES and REM codes cannot be inferred from circular titles or solvency', () => {
  const cases=[tax('Reglamento de Ejecución de la Comisión (NEW_RES)','res'),tax('Solvencia de los establecimientos financieros (NEW_REM)','rem')];
  attachReportingFiles(cases,[payments,solvency]);
  assert.deepEqual(cases.map(t=>t.reportingFiles),[[],[]]);
});

test('TID receives both entry-point documents but not the administrative notice', () => {
  const item = tax('Tasas de descuento y de intercambio (es-be-tid)', 'tid');
  const files = documents('es-be-tid');
  const official = { name:'Tasas de descuento', sourceUrl:reportingModuleOverrides.get('es-be-tid')+'/',
    files:[...files,{url:'https://www.bde.es/comunicacion_actividad_objeto_de_declaracion.pdf'}] };
  attachReportingFiles([item],[payments,official]);
  assert.deepEqual(item.reportingFiles.map(file=>file.url),files.map(file=>file.url));
});

test('direct historic REM PDF is accepted only for its verified edition and revision', async () => {
  const { scrapeReportingModule } = require('../src/reportingModules');
  const expected = documents('rem_3.0.1')[0];
  const direct = await scrapeReportingModule({goto(){assert.fail('must not navigate a PDF as HTML')}},
    expected.url, 'REM', 'Establecimientos financieros de crédito');
  const target = tax('Remuneración (REM_3.0.1)', 'rem');
  const other = tax('Correlaciones y cuadres REM 3.0.1 (REM_OTHER)', 'rem');
  attachReportingFiles([target,other],[direct]);
  assert.deepEqual(target.reportingFiles, []); // metadata has not been verified yet
  direct.files[0] = {...direct.files[0], contentLength:expected.contentLength, lastModified:expected.lastModified};
  attachReportingFiles([target,other],[solvency,remuneration,direct]);
  assert.deepEqual(target.reportingFiles.map(file=>file.url),[expected.url]);
  assert.deepEqual(other.reportingFiles,[]);
});
