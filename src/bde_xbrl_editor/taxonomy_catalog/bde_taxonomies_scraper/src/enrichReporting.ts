import { readFileSync, renameSync, writeFileSync } from 'node:fs';
import { attachReportingFiles } from './attachReportingFiles';
import { TaxonomyData } from './types';

// Apply a freshly extracted index without running Playwright a second time.
const [catalog, index] = process.argv.slice(2);
const data: TaxonomyData = JSON.parse(readFileSync(catalog, 'utf8'));
attachReportingFiles(data.taxonomies, data.reportingModules, JSON.parse(readFileSync(index, 'utf8')));
data.metadata.taxonomiesWithUpdates = data.taxonomies.filter(
  t => t.hasEntryPointUpdates || t.hasReportingFileUpdates
).length;
const temp = catalog + '.' + process.pid + '.tmp';
writeFileSync(temp, JSON.stringify(data, null, 2) + '\n');
renameSync(temp, catalog);
