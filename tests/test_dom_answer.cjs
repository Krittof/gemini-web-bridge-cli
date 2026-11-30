// Exercise the actual extension parser with zero-size and hidden answer roots.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '..', 'extension', 'src', 'content', 'bridge-dom.js'), 'utf8');
const context = {
  chrome: { runtime: { onMessage: { addListener() {} } } },
  window: { getComputedStyle: (el) => el.style },
  document: {},
  Node: { ELEMENT_NODE: 1, TEXT_NODE: 3 },
  setTimeout() {},
};
vm.runInNewContext(source, context);

function element(tag) {
  return {
    nodeType: 1,
    tagName: tag.toUpperCase(),
    isConnected: true,
    hidden: false,
    className: '',
    parentElement: null,
    childNodes: [],
    style: { display: 'block', visibility: 'visible', opacity: '1' },
    getAttribute() { return null; },
    getBoundingClientRect() { return { width: 0, height: 0 }; },
    closest() { return null; },
    contains(other) { return other === this; },
    querySelectorAll() { return []; },
    querySelector() { return null; },
  };
}

const answer = 'Hello from an occluded Chromium window.';
const container = element('model-response');
const root = element('message-content');
root.parentElement = container;
root.childNodes = [{ nodeType: 3, nodeValue: answer }];
container.querySelectorAll = (selector) => (selector === 'message-content, .model-response-text' ? [root] : []);
const extract = context.GeminiBridgeDOM.extractResponseMarkdown;

assert.equal(extract(container), answer, 'zero geometry must not hide a CSS-visible answer');
root.style.display = 'none';
assert.equal(extract(container), '', 'CSS-hidden answer must be ignored');
root.style.display = 'block';
container.style.visibility = 'hidden';
assert.equal(extract(container), '', 'answer hidden by an ancestor must be ignored');
container.style.visibility = 'visible';
root.closest = () => ({ tagName: 'MODEL-THOUGHTS' });
assert.equal(extract(container), '', 'thinking content must be ignored');
