import test from 'node:test';
import assert from 'node:assert/strict';
import { prepareSplitCandidate } from '../src/utils/editorSplit.mjs';

const polygon = (x) => ({type:'Polygon',coordinates:[[[x,0],[x+1,0],[x+1,1],[x,0]]]});
const base = {type:'FeatureCollection',features:[
  {type:'Feature',id:'a',properties:{feature_id:'old-a',class_code:2},geometry:polygon(0)},
  {type:'Feature',id:'b',properties:{feature_id:'old-b',class_code:1},geometry:polygon(3)},
]};

test('拆分候选继承地类、生成互不相同的新业务编号并保持其他图斑', () => {
  let n = 0;
  const result = prepareSplitCandidate(base,'a',[polygon(0),polygon(1)],()=>`client-${++n}`);
  assert.deepEqual(result.parts.map((f)=>f.properties),[
    {feature_id:'client-1',class_code:2},{feature_id:'client-2',class_code:2},
  ]);
  assert.equal(result.collection.features.length,3);
  assert.deepEqual(result.collection.features[2],base.features[1]);
  assert.equal(base.features.length,2);
  assert.equal(base.features[0].properties.feature_id,'old-a');
});

test('目标不存在、返回部分不足或重复编号都不能生成候选', () => {
  assert.throws(()=>prepareSplitCandidate(base,'missing',[polygon(0),polygon(1)],()=> 'client-1'));
  assert.throws(()=>prepareSplitCandidate(base,'a',[polygon(0)],()=> 'client-1'));
  assert.throws(()=>prepareSplitCandidate(base,'a',[polygon(0),polygon(1)],()=> 'client-1'));
});
