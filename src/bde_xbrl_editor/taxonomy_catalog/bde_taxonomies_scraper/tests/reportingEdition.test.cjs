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
const remuneration = {
  sourceUrl: reportingModuleOverrides.get('rem_3.2.2'),
  name:'Remuneración de las personas con alta remuneración',
  files:[...documents('rem_3.2.2'), {url:'https://www.bde.es/unversioned.xlsx'}],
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

test('REM 3.2.2 only receives the confirmed SOLV_RMHE PDF scopes', () => {
  const item=tax('Remuneración (REM_3.2.2)','rem');
  attachReportingFiles([item],[solvency,remuneration]);
  assert.deepEqual(item.reportingFiles.map(f=>f.url),documents('rem_3.2.2').map(f=>f.url));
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
