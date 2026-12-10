import {Component, ElementRef, HostListener, Input, forwardRef, inject} from '@angular/core';
import {ControlValueAccessor, NG_VALUE_ACCESSOR} from '@angular/forms';

export interface SelectOption {value: string | number; label: string; disabled?: boolean;}
let nextSelectId = 0;

@Component({
  selector: 'ui-select', standalone: true,
  providers: [{provide: NG_VALUE_ACCESSOR, useExisting: forwardRef(() => UiSelect), multi: true}],
  template: `
    <button type="button" class="select-trigger" [id]="inputId" role="combobox"
      [attr.aria-label]="ariaLabel || null" aria-haspopup="listbox" [attr.aria-expanded]="open"
      [attr.aria-controls]="open ? menuId : null" [attr.aria-activedescendant]="open && activeIndex >= 0 ? menuId + '-' + activeIndex : null"
      [disabled]="disabled" (click)="toggle()" (keydown)="keydown($event)" (blur)="close(); onTouched()">
      <span class="select-value">{{selectedLabel}}</span>
      <svg class="select-chevron" [class.is-open]="open" viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="m6 8 4 4 4-4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
    </button>
    @if (open) {
      <div class="select-menu" role="listbox" [id]="menuId" [attr.aria-label]="ariaLabel || 'Options'"
        [style.left.px]="left" [style.top.px]="top" [style.bottom.px]="bottom" [style.width.px]="width" [style.max-height.px]="maxHeight">
        @for (option of options; track option.value; let index = $index) {
          <div class="select-option" role="option" [id]="menuId + '-' + index"
            [attr.aria-selected]="option.value === value" [attr.aria-disabled]="!!option.disabled"
            [class.is-selected]="option.value === value" [class.is-highlighted]="index === activeIndex"
            (mousedown)="$event.preventDefault()" (mouseenter)="highlight(index)" (click)="choose(index)">
            <span>{{option.label}}</span>
            @if (option.value === value) {<svg viewBox="0 0 20 20" fill="none" aria-hidden="true"><path d="m5 10 3 3 7-7" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>}
          </div>
        } @empty {<div class="select-empty">No options available</div>}
      </div>
    }
  `
})
export class UiSelect implements ControlValueAccessor {
  @Input() options: SelectOption[] = [];
  @Input('aria-label') ariaLabel = '';
  @Input() inputId = 'select-' + ++nextSelectId;
  @Input() disabled = false;
  private host = inject<ElementRef<HTMLElement>>(ElementRef);
  readonly menuId = this.inputId + '-listbox';
  value: string | number = ''; open = false; activeIndex = -1;
  left = 0; top: number | null = 0; bottom: number | null = null; width = 0; maxHeight = 280;
  private search = ''; private searchAt = 0;
  private onChange: (value: string | number) => void = () => {};
  onTouched = () => {};
  get selectedLabel() { return this.options.find(option => option.value === this.value)?.label || 'Choose an option'; }
  writeValue(value: string | number) { this.value = value; }
  registerOnChange(callback: (value: string | number) => void) { this.onChange = callback; }
  registerOnTouched(callback: () => void) { this.onTouched = callback; }
  setDisabledState(disabled: boolean) { this.disabled = disabled; if (disabled) this.close(); }
  toggle() { if (this.open) this.close(); else this.show(); }
  show() {
    if (this.disabled || this.host.nativeElement.closest('fieldset:disabled')) return;
    const rect = this.host.nativeElement.querySelector('button')!.getBoundingClientRect();
    this.width = Math.min(Math.max(rect.width, 180), window.innerWidth - 24);
    this.left = Math.max(12, Math.min(rect.left, window.innerWidth - this.width - 12));
    const below = window.innerHeight - rect.bottom - 16, above = rect.top - 16;
    const height = Math.min(280, this.options.length * 40 + 12);
    const upward = below < height && above > below;
    this.maxHeight = Math.max(40, Math.min(280, upward ? above : below));
    this.top = upward ? null : rect.bottom + 6;
    this.bottom = upward ? window.innerHeight - rect.top + 6 : null;
    const selected = this.options.findIndex(option => option.value === this.value && !option.disabled);
    this.activeIndex = selected >= 0 ? selected : this.options.findIndex(option => !option.disabled);
    this.open = true;
    this.revealActive();
  }
  close() { this.open = false; this.search = ''; }
  highlight(index: number) { if (!this.options[index]?.disabled) this.activeIndex = index; }
  choose(index: number) {
    const option = this.options[index];
    if (this.disabled || !option || option.disabled || this.host.nativeElement.closest('fieldset:disabled')) return;
    this.value = option.value; this.onChange(option.value); this.onTouched(); this.close();
  }
  private move(direction: number) {
    for (let step = 1; step <= this.options.length; step++) {
      const index = (this.activeIndex + direction * step + this.options.length) % this.options.length;
      if (!this.options[index].disabled) { this.activeIndex = index; this.revealActive(); break; }
    }
  }
  private revealActive() {
    requestAnimationFrame(() => {
      if (!this.open) return;
      const menu = this.host.nativeElement.querySelector<HTMLElement>('.select-menu');
      const option = this.host.nativeElement.querySelector<HTMLElement>('#' + this.menuId + '-' + this.activeIndex);
      if (!menu || !option) return;
      if (option.offsetTop < menu.scrollTop) menu.scrollTop = option.offsetTop;
      else if (option.offsetTop + option.offsetHeight > menu.scrollTop + menu.clientHeight)
        menu.scrollTop = option.offsetTop + option.offsetHeight - menu.clientHeight;
    });
  }
  keydown(event: KeyboardEvent) {
    if (this.disabled) return;
    if (event.key === 'Tab') { this.close(); return; }
    if (event.key === 'Escape') { if (this.open) { event.preventDefault(); event.stopPropagation(); this.close(); } return; }
    if (['ArrowDown', 'ArrowUp', 'Home', 'End', 'Enter', ' '].includes(event.key)) {
      event.preventDefault();
      if (!this.open) { this.show(); return; }
      if (event.key === 'Enter' || event.key === ' ') this.choose(this.activeIndex);
      else if (event.key === 'Home' || event.key === 'End') {
        this.activeIndex = event.key === 'Home' ? -1 : 0;
        this.move(event.key === 'Home' ? 1 : -1);
      } else this.move(event.key === 'ArrowDown' ? 1 : -1);
    } else if (event.key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.preventDefault(); if (!this.open) this.show();
      const now = Date.now(); this.search = now - this.searchAt < 700 ? this.search + event.key : event.key; this.searchAt = now;
      const index = this.options.findIndex(option => !option.disabled && option.label.toLowerCase().startsWith(this.search.toLowerCase()));
      if (index >= 0) { this.activeIndex = index; this.revealActive(); }
    }
  }
  @HostListener('document:pointerdown', ['$event']) outside(event: PointerEvent) {
    if (this.open && !this.host.nativeElement.contains(event.target as Node)) { this.close(); this.onTouched(); }
  }
  @HostListener('window:resize') resize() { this.close(); }
  @HostListener('document:scroll', ['$event']) scroll(event: Event) {
    if (this.open && !(event.target as HTMLElement)?.closest?.('.select-menu')) this.close();
  }
}
