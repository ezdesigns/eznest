'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const cuts = require('../cut-mapping.js');
const source = fs.readFileSync(require.resolve('../web.js'), 'utf8');
const code = source.slice(source.indexOf('function conflictingCutLabel('), source.indexOf('async function readEntry('));
const mismatch = (spot='Thru-cut', layer='kiss-cut') =>
  Error(`Conflicting cut types for spot ${spot} on layer ${layer}. Correct the shop mapping or source file.`);
const preserved = 'Original artwork and existing bleed retained without resizing.';
function documentWith(spot='Thru-cut', operation='thru') {
  return {artworkPreserved:true, preparationReview:false, registrationPaintRemoved:0, excludedGuideCount:0,
    warnings:[preserved], parts:[{cutCounts:{thru:0, kiss:0, contour:0, [operation]:1},
      previewCuts:[{sourceSpot:spot, operation}]}]};
}
const file = {name:'sample.ai'};
function attempt(error, data, accept=true) {
  const calls=[], prompts=[];
  const ctx={EZNCuts:cuts, status:()=>{}, window:{confirm:message=>{prompts.push(message);return accept;}},
    api:async (url, request, input)=>{
      assert.equal(input,file);
      assert.equal(url,'/api/document/import-file');
      calls.push(request);
      if (calls.length===1) throw error;
      if (data instanceof Error) throw data;
      return data;
    }};
  vm.runInNewContext(code,ctx);
  return {result:ctx.importPdf(file,''), calls, prompts, ctx};
}
(async()=>{
  const initial=cuts.defaults();
  for (const [spot,layer,op] of [['Thru-cut','kiss-cut','thru'],['Kiss-cut','Thru-cut','kiss']]) {
    const data=documentWith(spot,op);
    const {result,calls,prompts,ctx}=attempt(mismatch(spot,layer),data);
    assert.equal(await result,data);
    assert.equal(calls.length,2);
    const layerRule=r=>r.cutMapping.rules.find(x=>x.source==='layer'&&x.name===layer);
    assert.notEqual(layerRule(calls[0]).operation,op);
    assert.equal(layerRule(calls[1]).operation,op);
    assert.equal(prompts.length,1);
    assert.ok(prompts[0].includes(op==='thru'?'through the backing':'backing intact'));
    assert.equal(await ctx.importPdf(file,''),data);
    assert.deepEqual(calls[2].cutMapping,calls[0].cutMapping);
    assert.equal(prompts.length,1);
    assert.equal(ctx.conflictingCutLabel({...calls[0],guideApproval:{}},mismatch()),null);
    assert.equal(ctx.conflictingCutLabel({...calls[0],cutApproval:{}},mismatch()),null);
  }
  const cancelled=attempt(mismatch(),documentWith(),false);
  await assert.rejects(cancelled.result,e=>e.importCancelled===true);
  const grouped=documentWith();
  grouped.parts[0].previewCuts.push({sourceSpot:'Thru-cut',operation:'thru'});
  grouped.parts[0].cutCounts.thru=2;
  grouped.parts.push(...documentWith().parts);
  const multi=attempt(mismatch(),grouped);
  assert.equal(await multi.result,grouped);
  assert.match(multi.prompts[0],/Use 3 through cuts/);
  for (const error of [mismatch('Unrecognized'),mismatch('Thru-cut','Outer / kiss-cut'),
      mismatch('Regmark'),mismatch('Kiss-cut'),mismatch('Thru-cut','kiss-cut custom'),Error('No cut lines found.')]) {
    const a=attempt(error,documentWith());
    await assert.rejects(a.result,e=>e===error);
    assert.equal(a.calls.length,1);assert.equal(a.prompts.length,0);
  }
  for (const change of [
    d=>d.parts=[],d=>d.parts[0].previewCuts=[],d=>d.parts[0].cutCounts.thru=2,
    d=>d.parts[0].cutCounts.kiss=1,d=>d.parts[0].previewCuts[0].sourceSpot=null,
    d=>d.parts[0].previewCuts[0].operation='kiss',d=>d.parts.push(...documentWith('Kiss-cut','kiss').parts),
    d=>d.parts[0].cutRefs=[{}],d=>d.excludedGuideCount=1,d=>d.registrationPaintRemoved=1,
    d=>d.warnings.push('duplicate removed'),d=>d.warnings=['mixed fill'],d=>d.artworkPreserved=false,
    d=>d.preparationReview=true,d=>d.parts[0].preparationNotes=['review']
  ]) {
    const data=documentWith();change(data);
    const error=mismatch(), a=attempt(error,data);
    await assert.rejects(a.result,e=>e===error);
    assert.equal(a.calls.length,2);assert.equal(a.prompts.length,0);
  }
  for (const extra of [{cutReview:{}},{guideReview:{}}, {},{message:'Unspecified cut type for CutContour'}]) {
    const error=mismatch(), a=attempt(error,Object.assign(mismatch(),extra));
    await assert.rejects(a.result,e=>e===error);
    assert.equal(a.calls.length,2);assert.equal(a.prompts.length,0);
  }
  assert.deepEqual(cuts.defaults(),initial);
  console.log('Per-file spot review passed for through, kiss, cancellation, unchanged defaults and blocked ambiguity.');
})().catch(e=>{console.error(e);process.exitCode=1;});
