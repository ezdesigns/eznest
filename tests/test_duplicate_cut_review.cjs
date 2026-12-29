'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const cuts = require('../cut-mapping.js');
const source = fs.readFileSync(require.resolve('../web.js'), 'utf8');
const code = source.slice(source.indexOf('function reviewCutOutlines('), source.indexOf('async function readEntry('));
const file = {name:'two outlines.pdf'};
const page = {page:3, viewBox:[0,0,80,30], image:'data:image/png;base64,',
  paths:[{d:'M1 1 H20 V20 Z'}, {d:'M50 1 H70 V20 Z'}]};
const duplicate = {cutReview:{kind:'duplicate',id:'pair',sourceHash:'hash',count:2,pages:[page]}};
const unnamed = {cutReview:{id:'other',sourceHash:'hash',count:1,pages:[{...page,page:2,paths:page.paths.slice(0,1)}]}};
const guide = {guideReview:{id:'guide',sourceHash:'hash',lines:[{id:'a',page:3,lengthMm:100}],pages:[page]}};
const mismatch = Error('Conflicting cut types for spot Thru-cut on layer kiss-cut. Correct the shop mapping or source file.');
const ready = {documentId:'ready', preparationReview:false};

// Drive the actual dialog handlers and inspect snapshots of each import request.
function attempt(responses, actions) {
  const calls = [], elements = {};
  const node = tag => ({
    tag, children:[], dataset:{}, attrs:{},
    append(...items) { this.children.push(...items); },
    replaceChildren() { this.children = []; },
    setAttribute(key, value) { this.attrs[key] = value; },
    addEventListener(name, callback) { this[name] = callback; },
    removeEventListener(name, callback) { assert.equal(this[name],callback); delete this[name]; },
    focus() {}, close() {},
    showModal() {
      const action = actions.shift();
      if (tag === 'guide-review') {
        assert.equal(action,'exclude');
        $('guide-exclude').onclick();
        return;
      }
      assert.equal(tag,'cut-review');
      const review = responses[calls.length-1].cutReview;
      const choice = $('cut-review-operation'), accept = $('cut-review-accept'), pages = $('cut-review-pages');
      assert.equal(choice.value,'');
      assert.equal(accept.disabled,true);
      assert.equal(pages.dataset.operation,'');
      const paths = pages.children[0].children[1].children[0].children.filter(n => n.tag === 'path');
      assert.deepEqual(paths.map(p => p.attrs.d),review.pages[0].paths.map(p => p.d));
      if (review.kind === 'duplicate') {
        assert.match($('cut-review-title').textContent,/keep/i);
        assert.match($('cut-review-summary').textContent,/2 highlighted outlines.*through cut.*kiss cut/);
        assert.equal(accept.textContent,'Keep selected cut');
      } else {
        assert.equal($('cut-review-title').textContent,'Are these the cut lines?');
        assert.match($('cut-review-summary').textContent,/no cut name/);
        assert.equal(accept.textContent,'Use these cut lines');
      }
      if (action === 'escape') return this.cancel({preventDefault() {}});
      if (action === 'cancel') return $('cut-review-cancel').onclick();
      assert.ok(['thru','kiss'].includes(action));
      choice.value = action; choice.onchange();
      assert.equal(pages.dataset.operation,action);
      assert.equal(accept.disabled,false);
      accept.onclick();
      assert.equal(pages.children.length,0);
    }
  });
  const $ = id => elements[id] ||= node(id);
  const context = {EZNCuts:cuts, $, NS:'svg', status() {},
    document:{createElement:node,createElementNS:(_,tag)=>node(tag)},
    window:{confirm(){assert.fail('Unexpected additional confirmation');}},
    async api(url, request, input) {
      assert.equal(input,file);
      assert.equal(url,'/api/document/import-file');
      calls.push(JSON.parse(JSON.stringify(request)));
      if (calls.length <= responses.length) throw responses[calls.length-1];
      return ready;
    }};
  vm.runInNewContext(code,context);
  return {result:context.importPdf(file,''), calls};
}

(async () => {
  for (const operation of ['thru','kiss']) {
    const {result,calls} = attempt([duplicate],[operation]);
    assert.equal(await result,ready);
    assert.equal(calls.length,2);
    assert.deepEqual(calls[1],{...calls[0],duplicateApproval:{id:'pair',sourceHash:'hash',operation}});
  }
  for (const action of ['escape','cancel']) {
    const {result,calls} = attempt([duplicate],[action]);
    await assert.rejects(result,e => e.importCancelled === true);
    assert.equal(calls.length,1);
  }
  for (const [reviews,actions] of [
    [[guide,unnamed,duplicate],['exclude','kiss','thru']],
    [[duplicate,unnamed,guide],['thru','kiss','exclude']]
  ]) {
    const {result,calls} = attempt(reviews,actions);
    assert.equal(await result,ready);
    assert.equal(calls.length,4);
    assert.deepEqual(calls[3],{...calls[0],
      cutApproval:{id:'other',sourceHash:'hash',operation:'kiss',pages:[2]},
      guideApproval:{id:'guide',sourceHash:'hash',excludedIds:['a']},
      duplicateApproval:{id:'pair',sourceHash:'hash',operation:'thru'}});
  }
  for (const blocked of [duplicate,mismatch]) {
    const {result,calls} = attempt([duplicate,blocked],['kiss']);
    await assert.rejects(result,e => e === blocked);
    assert.equal(calls.length,2);
  }
  console.log('Duplicate cut review passed for both operations, mixed approvals, cancellation and no second prompt.');
})().catch(e => { console.error(e); process.exitCode=1; });
