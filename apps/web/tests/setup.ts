/** Vitest setup — polyfills jsdom-lacking APIs antd's responsive
 *  observer needs at module-import time. */
if (typeof window !== 'undefined' && !window.matchMedia) {
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    value: (query: string) => ({
      matches: false,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  });
}

// ResizeObserver is also touched by some antd internals (Drawer).
if (typeof window !== 'undefined' && !window.ResizeObserver) {
  class ResizeObserverPolyfill {
    observe() {}
    unobserve() {}
    disconnect() {}
  }
  (window as unknown as { ResizeObserver: typeof ResizeObserverPolyfill }).ResizeObserver =
    ResizeObserverPolyfill;
}

// getComputedStyle gap: jsdom returns "" for some shorthand properties
// (gap, gridGap) which antd reads. Stub a non-empty value.
const originalGetComputedStyle = window.getComputedStyle;
window.getComputedStyle = function (elt: Element, pseudoElt?: string | null) {
  const result = originalGetComputedStyle.call(this, elt, pseudoElt);
  try {
    if (result.getPropertyValue('gap') === '') {
      Object.defineProperty(result, 'gap', { value: '0px', configurable: true });
    }
  } catch {
    /* readonly — best effort */
  }
  return result;
};