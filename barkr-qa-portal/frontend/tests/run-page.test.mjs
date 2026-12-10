import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import {createEnvironmentInjector, inject, runInInjectionContext, signal} from '@angular/core';

// Exercise the real component methods without bootstrapping its browser application.
const source = ts.createSourceFile('main.ts', readFileSync(new URL('../src/main.ts', import.meta.url), 'utf8'), ts.ScriptTarget.Latest, true);
const original = source.statements.find(node => ts.isClassDeclaration(node) && node.name?.text === 'RunPage');
assert.ok(original, 'RunPage component must exist');
const component = ts.factory.updateClassDeclaration(original, original.modifiers?.filter(modifier => !ts.isDecorator(modifier)), original.name, original.typeParameters, original.heritageClauses, original.members);
const javascript = ts.transpileModule(ts.createPrinter().printNode(ts.EmitHint.Unspecified, component, source), {compilerOptions: {target: ts.ScriptTarget.ES2022, useDefineForClassFields: false}}).outputText;
class TestPortal {}
class TestRouter {}
const context = vm.createContext({inject, signal, Portal: TestPortal, Router: TestRouter, ASSETS: ['all', 'watch'], FormData});
vm.runInContext(javascript + '\nglobalThis.Component = RunPage;', context);

function setup(api = async () => [], admin = true) {
  const navigation = [];
  const portal = {isAdmin: () => admin, canRun: mode => admin || ['input', 'database'].includes(mode), maxUploadMB: signal(1024), active: signal(undefined), selected: signal(null), api, refresh: async () => {}};
  const router = {navigate: async value => { navigation.push(value); }};
  const injector = createEnvironmentInjector([{provide: TestPortal, useValue: portal}, {provide: TestRouter, useValue: router}], null);
  const page = runInInjectionContext(injector, () => new context.Component());
  return {page, portal, navigation};
}

test('QA users see only non-writing workflows and cannot submit a forged write mode', async () => {
  const requests = [];
  const {page} = setup(async url => { requests.push(url); return []; }, false);
  assert.equal(page.mode, 'input');
  assert.equal(page.modes.map(mode => mode.id).join(','), 'input,database');
  page.chooseMode('load'); assert.equal(page.mode, 'input');
  page.mode = 'check'; await page.submit();
  assert.match(page.error(), /Administrator access/); assert.equal(requests.length, 0);
});

test('opens new executions in Run Details instead of showing results on Run Pipeline', async () => {
  const {page, portal, navigation} = setup(async () => ({id: 'RUN-NEW', status: 'QUEUED'}));
  portal.selected.set({id: 'RUN-OLDER', status: 'FAILED'});
  page.validateFile(new File(['[]'], 'watch.json', {type: 'application/json'}));
  await page.submit();
  assert.equal(portal.selected().id, 'RUN-NEW');
  assert.equal(navigation.length, 1);
  assert.equal(navigation[0].join('/'), '/runs/RUN-NEW');
});

test('an uploaded file defaults to the full pipeline and exposes every QA mode', async () => {
  const bodies = [];
  const {page} = setup(async (url, options) => {
    if (url === '/runs') { bodies.push(options.body); return {id: 'PIPELINE'}; }
    return [];
  });
  assert.equal(page.mode, 'check');
  assert.equal(page.modes.map(mode => mode.id).join(','), 'check,input,database,load');
  const file = new File(['[{"ID":"original"}]'], 'upload.json', {type: 'application/json'});
  page.validateFile(file);
  await page.submit();
  assert.equal(bodies[0].get('mode'), 'check');
  assert.equal(await bodies[0].get('file').text(), '[{"ID":"original"}]');
});

test('keeps the exact uploaded file when changing modes, including database and back', () => {
  const {page} = setup();
  const file = new File(['[]'], 'watch.json', {type: 'application/json'});
  page.validateFile(file);
  for (const mode of ['check', 'database', 'check', 'database', 'check']) {
    page.chooseMode(mode);
    assert.equal(page.file(), file);
  }
});

test('accepts a 575 MB batch and keeps the previous file if a replacement is too large', () => {
  const {page} = setup();
  // File metadata avoids allocating a gigabyte just to exercise the selection gate.
  const batch = {name: 'artwork.json', size: 575 * 1024 * 1024};
  page.validateFile(batch);
  assert.equal(page.file(), batch);
  assert.equal(page.error(), '');
  page.validateFile({name: 'too-large.json', size: 1024 * 1024 * 1024 + 1});
  assert.equal(page.file(), batch);
  assert.match(page.error(), /1,024 MB/);
});

test('restores the per-mode source and keeps a valid listing limit when switching modes', () => {
  const {page} = setup();
  page.sourceId = 'check-file';
  page.sampling = 'limit';
  page.limit = 25;
  page.chooseMode('database');
  assert.equal(page.sourceId, '');
  page.chooseMode('input');
  page.sourceId = 'input-file';
  page.chooseMode('check');
  assert.equal(page.sourceId, 'check-file');
  assert.equal(page.sampling, 'limit');
  assert.equal(page.limit, 25);
});

test('database QA submits without an uploaded JSON file and preserves it when returning', async () => {
  const bodies = [];
  const {page} = setup(async (url, options) => {
    if (url === '/runs') { bodies.push(options.body); return {id: 'TEST'}; }
    return [];
  });
  const file = new File(['[]'], 'watch.json', {type: 'application/json'});
  page.validateFile(file);
  page.chooseMode('database');
  await page.submit();
  assert.equal(bodies[0].get('mode'), 'database');
  assert.equal(bodies[0].has('file'), false);
  page.chooseMode('check');
  assert.equal(page.file(), file);
});

test('loads existing files for the full pipeline', async () => {
  const urls = [];
  const {page} = setup(async url => { urls.push(url); return [{id: 'load-file'}]; });
  await page.loadSources();
  assert.equal(urls.join(','), '/sources?mode=check');
  assert.equal(page.sources()[0].id, 'load-file');
  assert.equal(page.sourcesLoading(), false);
});

test('a listing count limit sends only the chosen maximum', async () => {
  const bodies = [];
  const {page} = setup(async (url, options) => { bodies.push(options.body); return {id: 'LIMIT'}; });
  page.validateFile(new File(['[]'], 'cards.json'));
  page.sampling = 'limit'; page.limit = 7;
  await page.submit();
  assert.equal(bodies[0].get('limit'), '7');
  assert.equal(bodies[0].has('selectedRows'), false);
  page.limit = 0;
  await page.submit();
  assert.equal(bodies.length, 1);
  assert.match(page.error(), /whole listing count/);
});

test('selects exact source rows across pages without uploading the file again at submission', async () => {
  const requests = [];
  const {page} = setup(async (url, options) => {
    requests.push({url, options});
    if (url === '/runs') return {id: 'SELECTED'};
    if (url === '/listings/preview') return {previewId: 'preview'};
    return {previewId: 'preview', rows: url.includes('page=2') ? [{rowNumber: 30}] : [{rowNumber: 1}, {rowNumber: 2}], page: 1};
  });
  page.validateFile(new File(['[]'], 'cards.json'));
  page.sampling = 'selected';
  await page.previewListings();
  page.toggleRow(2);
  await page.previewListings(2);
  page.selectPage();
  await page.submit();
  const body = requests.find(request => request.url === '/runs').options.body;
  assert.equal(body.get('previewId'), 'preview');
  assert.equal(body.get('selectedRows'), '[2,30]');
  assert.equal(body.has('file'), false);
  assert.equal(body.has('limit'), false);
  assert.equal(requests.filter(request => request.url === '/listings/preview').length, 1);
});

test('an empty individual selection cannot fall back to loading every record', async () => {
  const {page} = setup(() => { assert.fail('An empty selection must not submit'); });
  page.validateFile(new File(['[]'], 'cards.json'));
  page.sampling = 'selected';
  await page.submit();
  assert.match(page.error(), /at least one listing/);
});

test('changing the source clears its prior preview and selected listings', () => {
  const {page} = setup();
  page.listingPage.set({previewId: 'old', rows: [{rowNumber: 2}]});
  page.selectedRows.set([2]);
  page.validateFile(new File(['[]'], 'replacement.json'));
  assert.equal(page.listingPage(), null);
  assert.equal(page.selectedRows().length, 0);
});

test('a delayed preview cannot replace the newly chosen source', async () => {
  let resolvePreview;
  const {page} = setup(async (url, options) => {
    if (url === '/listings/preview') return new Promise(resolve => { resolvePreview = resolve; });
    return {previewId: 'old', rows: [{rowNumber: 1}]};
  });
  page.validateFile(new File(['[]'], 'first.json'));
  const pending = page.previewListings();
  page.validateFile(new File(['[]'], 'second.json'));
  resolvePreview({previewId: 'old'});
  await pending;
  assert.equal(page.listingPage(), null);
  assert.equal(page.file().name, 'second.json');
});

test('switching to database QA clears individual rows and balanced sampling is database-only', () => {
  const {page} = setup();
  page.sampling = 'selected'; page.selectedRows.set([1, 3]);
  page.chooseMode('database');
  assert.equal(page.sampling, 'all');
  assert.equal(page.selectedRows().length, 0);
  page.sampling = 'balanced';
  page.chooseMode('check');
  assert.equal(page.sampling, 'all');
  assert.equal(page.workflowSteps().join(','), 'Read JSON,SOT validation,Load to DB,Database QA,Reports');
});

test('local QA and explicit load-only choices are sent without mode conversion', async () => {
  const bodies = [];
  const {page} = setup(async (url, options) => {
    if (url === '/runs') { bodies.push(options.body); return {id: 'MODE'}; }
    return [];
  });
  page.validateFile(new File(['[]'], 'watch.json'));
  for (const mode of ['input', 'load']) {
    page.chooseMode(mode); await page.submit();
    assert.equal(bodies.at(-1).get('mode'), mode);
  }
});
