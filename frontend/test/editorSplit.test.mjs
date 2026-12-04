import test from 'node:test';
import assert from 'node:assert/strict';
import { prepareSplitCandidate, prepareRedrawCandidate, redrawGeometry } from '../src/utils/editorSplit.mjs';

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

test('重画候选保留业务编号与地类，不修改原画布和相邻图斑', () => {
  const result = prepareRedrawCandidate(base,'a',polygon(5));
  assert.equal(result.feature.id,'a');
  assert.deepEqual(result.feature.properties,base.features[0].properties);
  assert.deepEqual(result.collection.features[1],base.features[1]);
  assert.deepEqual(base.features[0].geometry,polygon(0));
  assert.deepEqual(result.feature.geometry,polygon(5));
  assert.throws(()=>prepareRedrawCandidate(base,'missing',polygon(5)));
  assert.throws(()=>prepareRedrawCandidate(base,'a',{type:'LineString',coordinates:[]}));
});

test('重画保留原内环，不接受多部件或不完整边界', () => {
  const hole=[[0.1,0.1],[0.2,0.1],[0.2,0.2],[0.1,0.1]];
  const original={type:'Polygon',coordinates:[polygon(0).coordinates[0],hole]};
  const points=[[0,0],[1,0],[1,1],[0,1]];
  const geometry=redrawGeometry(original,points);
  assert.deepEqual(geometry.coordinates[1],hole);
  assert.deepEqual(geometry.coordinates[0][0],geometry.coordinates[0].at(-1));
  assert.throws(()=>redrawGeometry({type:'MultiPolygon',coordinates:[]},points));
  assert.throws(()=>redrawGeometry(original,points.slice(0,2)));
});
