import { expect, test } from 'vitest';
import { initialNavigation, navigate,supportsRepresentation } from './state';
import {readFileSync} from 'node:fs';
import type {PreparedView,Destination} from '../contracts';

const prepared:PreparedView=JSON.parse(readFileSync(new URL('../../fixtures/prepared-views/scenario-context.json',import.meta.url),'utf8'));

test('following a destination and returning restores selection and the exact camera', () => {
  const selected = navigate(initialNavigation, { type: 'select', selection: { kind: 'element', id: 'ENT-001' } });
  const followed = navigate(selected, { type: 'go', previousCamera: { x: -210, y: 50, zoom: 0.7 }, frame: {
    location: { aspect: 'implementation', parent: 'ART-001' }, selection: { kind: 'element', id: 'ART-002' }, camera: null, limit: 60,
  } });
  const returned = navigate(followed, { type: 'back' });
  expect(returned.current.selection).toEqual(selected.current.selection);
  expect(returned.current.camera).toEqual({ x: -210, y: 50, zoom: 0.7 });
  expect(returned.current.location).toEqual(initialNavigation.current.location);
  expect(returned.history).toHaveLength(0);
});

test('camera movement and selection do not push history or change location', () => {
  const state = navigate(initialNavigation, { type: 'camera', camera: { x: 42, y: 90, zoom: 1.2 } });
  const selected = navigate(state, { type: 'select', selection: { kind: 'aspect', id: 'modules' } });
  expect(selected.history).toHaveLength(0);
  expect(selected.current.location).toEqual(state.current.location);
  expect(selected.current.camera).toEqual(state.current.camera);
});

test('camera feedback cannot replace a pending destination and selecting cancels that destination',()=>{
  const followed=navigate(initialNavigation,{type:'go',previousCamera:{x:0,y:0,zoom:1},frame:{location:{aspect:'implementation',parent:'CA-038'},selection:{kind:'element',id:'CA-038'},camera:null,limit:60}});
  const moving=navigate(followed,{type:'camera',camera:{x:-100,y:-200,zoom:4}});
  expect(moving.target?.camera).toBeNull();
  expect(moving.current.camera).toEqual({x:-100,y:-200,zoom:4});
  const selected=navigate(moving,{type:'select',selection:{kind:'element',id:'CA-030'}});
  expect(selected.target).toBeNull();
  expect(selected.current.selection).toEqual({kind:'element',id:'CA-030'});
  expect(selected.transition).toBe(moving.transition);
  const returned=navigate(selected,{type:'back'});
  expect(returned.target?.camera).toEqual({x:0,y:0,zoom:1});
});

test('scope and lens change independently and Back restores the complete investigation context',()=>{
  const camera={x:-30,y:80,zoom:4};
  const frame:Destination={location:{aspect:'user_scenarios',parent:'DSC-029'},selection:{kind:'element',id:'DSC-029'},camera:null,limit:60};
  let state=navigate(initialNavigation,{type:'prepare',view:prepared,frame,previousCamera:camera});
  expect(state.current.scope).toEqual({kind:'prepared',viewId:prepared.id});
  state=navigate(state,{type:'lens',lensId:'demo-focus',previousCamera:camera});
  expect(state.current.scope.kind).toBe('prepared');expect(state.target).toBeNull();
  state=navigate(state,{type:'scope',kind:'project',previousCamera:camera});
  expect(state.current.lensId).toBe('demo-focus');expect(state.current.camera).toEqual(camera);
  state=navigate(state,{type:'back'});
  expect(state.current.scope.kind).toBe('prepared');expect(state.current.lensId).toBe('demo-focus');
  state=navigate(state,{type:'back'});
  expect(state.current.lensId).toBe('demo-review');expect(state.current.preparedView).toBe(prepared);
  const moved=navigate(state,{type:'go',frame:{...frame,selection:{kind:'element',id:'CA-030'}},previousCamera:camera});
  expect(moved.current.scope).toEqual(state.current.scope);expect(moved.current.lensId).toBe(state.current.lensId);
  const outside=navigate(moved,{type:'goProject',frame:{...frame,selection:{kind:'element',id:'DSC-007'}},previousCamera:camera});
  expect(outside.current.scope.kind).toBe('project');
  const returned=navigate(outside,{type:'back'});
  expect(returned.current.scope.kind).toBe('prepared');expect(returned.current.selection).toEqual(moved.current.selection);
  expect(returned.current.camera).toEqual(camera);
  const closed=navigate(returned,{type:'closeView',previousCamera:camera});
  expect(closed.current.preparedView).toBeNull();expect(closed.current.lensId).toBeNull();expect(closed.current.scope.kind).toBe('project');
  expect(navigate(closed,{type:'back'}).current.preparedView).toBe(prepared);
});

test('coverage and map share pair selection while Back restores representation and camera after a trace jump',()=>{
  const view:PreparedView=JSON.parse(readFileSync(new URL('../../fixtures/prepared-views/coverage-sample.json',import.meta.url),'utf8'));
  const camera={x:-210,y:86,zoom:1.8};
  let state=navigate(initialNavigation,{type:'prepare',view,frame:{location:{aspect:null,parent:null},selection:null,camera,limit:60},previousCamera:camera});
  expect(state.current.representation).toBe('coverage');
  const pair={kind:'coveragePair' as const,sourceId:'REQ-004',targetId:'CA-001',mappingIds:[]};
  state=navigate(state,{type:'select',selection:pair});
  const switched=navigate(state,{type:'representation',representation:'map',previousCamera:camera});
  expect(switched.current.selection).toEqual(pair);expect(switched.current.camera).toEqual(camera);expect(switched.target).toBeNull();
  state=navigate(state,{type:'go',frame:{location:{aspect:'implementation',parent:null},selection:{kind:'element',id:'CA-001'},camera:null,limit:60},previousCamera:camera});
  expect(state.current.representation).toBe('map');
  state=navigate(state,{type:'back'});
  expect(state.current.representation).toBe('coverage');expect(state.current.selection).toEqual(pair);expect(state.current.camera).toEqual(camera);
});

test('a host launch is the initial frame and host representation updates preserve Back history',()=>{
  const view:PreparedView=JSON.parse(readFileSync(new URL('../../fixtures/prepared-views/scenario-investigation.json',import.meta.url),'utf8'));
  const camera={x:10,y:20,zoom:2};
  const launched=navigate(initialNavigation,{type:'prepare',view,initial:true,representation:'map',frame:{location:{aspect:null,parent:null},selection:null,camera,limit:60},previousCamera:camera});
  expect(launched.history).toEqual([]);expect(launched.current.representation).toBe('map');
  const switched=navigate(launched,{type:'representation',representation:'traces',previousCamera:camera});
  const host=navigate(switched,{type:'hostRepresentation',representation:'map'});
  expect(host.history).toBe(switched.history);expect(host.transition).toBe(switched.transition);
  expect(navigate(host,{type:'back'}).current.representation).toBe('map');
  expect(supportsRepresentation(view,'traces')).toBe(true);
  expect(supportsRepresentation(prepared,'traces')).toBe(false);
  expect(supportsRepresentation(null,'map')).toBe(true);
});
