import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';
import ts from 'typescript';
import '@angular/compiler';
import {createEnvironmentInjector, ElementRef, inject, runInInjectionContext, SimpleChange} from '@angular/core';
import {NgModel} from '@angular/forms';

const source = ts.createSourceFile('ui-select.ts', readFileSync(new URL('../src/ui-select.ts', import.meta.url), 'utf8'), ts.ScriptTarget.Latest, true);
const original = source.statements.find(node => ts.isClassDeclaration(node) && node.name?.text === 'UiSelect');
const modifiers = list => list?.filter(modifier => !ts.isDecorator(modifier) && modifier.kind !== ts.SyntaxKind.ExportKeyword);
const members = original.members.map(member => {
  if (ts.isPropertyDeclaration(member)) return ts.factory.updatePropertyDeclaration(member, modifiers(member.modifiers), member.name, member.questionToken || member.exclamationToken, member.type, member.initializer);
  if (ts.isMethodDeclaration(member)) return ts.factory.updateMethodDeclaration(member, modifiers(member.modifiers), member.asteriskToken, member.name, member.questionToken, member.typeParameters, member.parameters, member.type, member.body);
  return member;
});
const component = ts.factory.updateClassDeclaration(original, modifiers(original.modifiers), original.name, original.typeParameters, undefined, members);
const javascript = ts.transpileModule(ts.createPrinter().printNode(ts.EmitHint.Unspecified, component, source), {compilerOptions: {target: ts.ScriptTarget.ES2022, useDefineForClassFields: false}}).outputText;
const context = vm.createContext({inject, ElementRef, window: {innerWidth: 390, innerHeight: 844}, requestAnimationFrame: callback => callback()});
vm.runInContext('let nextSelectId = 0;\n' + javascript + '\nglobalThis.Component = UiSelect;', context);
function setup(rect = {left: 250, top: 700, bottom: 744, width: 170}) {
  const menu = {scrollTop: 0, clientHeight: 80};
  const host = {closest: () => null, contains: target => target === host, querySelector: selector => selector === 'button' ? {getBoundingClientRect: () => rect} : selector === '.select-menu' ? menu : {offsetTop: Number(selector.split('-').at(-1)) * 40, offsetHeight: 40}};
  const injector = createEnvironmentInjector([{provide: ElementRef, useValue: new ElementRef(host)}], null);
  const select = runInInjectionContext(injector, () => new context.Component());
  select.options = [{value: 'all', label: 'All time'}, {value: 7, label: 'Last 7 days'}, {value: 14, label: 'Last 14 days', disabled: true}, {value: 30, label: 'Last 30 days'}];
  return {select, host, menu};
}
function press(select, key) {
  let prevented = false;
  select.keydown({key, preventDefault() { prevented = true; }, stopPropagation() {}});
  return prevented;
}

test('custom menus keep numeric values and update Angular forms without writeValue feedback', async () => {
  const {select} = setup();
  const model = new NgModel(null, [], [], [select], null, 'always');
  model.model = 7;
  model.ngOnChanges({model: new SimpleChange(undefined, 7, true)});
  await Promise.resolve();
  assert.equal(select.value, 7);
  assert.equal(select.selectedLabel, 'Last 7 days');
  select.choose(3);
  assert.equal(model.control.value, 30);
  assert.equal(model.control.touched, true);
  assert.equal(select.open, false);
  select.writeValue('all');
  assert.equal(model.control.value, 30, 'parent updates do not emit back into the form');
  for (const disabled of [true, false]) {
    model.isDisabled = disabled;
    model.ngOnChanges({isDisabled: new SimpleChange(!disabled, disabled, false)});
    await Promise.resolve();
    assert.equal(select.disabled, disabled);
  }
  model.ngOnDestroy();
});

test('keyboard menus skip disabled choices, support endpoints and close on escape or tab', () => {
  const {select} = setup();
  select.writeValue(7);
  assert.equal(press(select, 'ArrowDown'), true);
  assert.equal(select.open, true);
  press(select, 'ArrowDown');
  assert.equal(select.activeIndex, 3);
  press(select, 'ArrowDown');
  assert.equal(select.activeIndex, 0);
  press(select, 'End');
  assert.equal(select.activeIndex, 3);
  press(select, 'Home');
  assert.equal(select.activeIndex, 0);
  press(select, 'l');
  assert.equal(select.activeIndex, 1);
  press(select, 'Enter');
  assert.equal(select.value, 7);
  assert.equal(select.open, false);
  select.show(); press(select, 'Escape'); assert.equal(select.open, false);
  select.show(); assert.equal(press(select, 'Tab'), false); assert.equal(select.open, false);
});

test('menus fit narrow viewports, open above low controls, and dismiss outside the control', () => {
  const {select, host} = setup();
  select.show();
  assert.ok(select.left >= 12 && select.left + select.width <= 378);
  assert.equal(select.top, null);
  assert.equal(select.bottom, 150, 'menu is anchored above the control near the viewport bottom');
  select.outside({target: host}); assert.equal(select.open, true);
  select.outside({target: {}}); assert.equal(select.open, false);
  select.show(); select.resize(); assert.equal(select.open, false);
});

test('disabled controls and disabled options cannot change the selected value', () => {
  const {select, host} = setup();
  const changes = [];
  select.registerOnChange(value => changes.push(value));
  select.writeValue('all');
  select.choose(2);
  assert.equal(changes.length, 0);
  select.show(); select.setDisabledState(true);
  assert.equal(select.open, false);
  select.choose(1); select.show(); press(select, 'Enter');
  assert.equal(select.open, false);
  assert.equal(changes.length, 0);
  select.setDisabledState(false);
  host.closest = () => ({});
  select.show(); assert.equal(select.open, false, 'disabled fieldsets also prevent opening');
});

test('opening a long menu scrolls only its options to reveal the current selection', () => {
  const {select, menu} = setup();
  select.writeValue(30); select.show();
  assert.equal(menu.scrollTop, 80);
  press(select, 'Home'); assert.equal(menu.scrollTop, 0);
});
