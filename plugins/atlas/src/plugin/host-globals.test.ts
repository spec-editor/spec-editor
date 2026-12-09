import {describe,it,expect} from 'vitest';
import * as React from 'react';
import * as ReactDOM from 'react-dom';
import * as jsxRuntime from 'react/jsx-runtime';
import * as xyflow from '@xyflow/react';
import {validateHostGlobals} from './host-globals';
import type {AtlasHostGlobals} from './shell';

const host=():AtlasHostGlobals=>({React,ReactDOM,jsxRuntime,xyflow,api:{registerView(){}}});
describe('host globals before shim evaluation',()=>{
  it('accepts complete host modules',()=>{
    const value=host();expect(validateHostGlobals(value)).toBe(value);
  });
  it('names the missing top-level module and rejects nested ui.reactFlow',()=>{
    const {xyflow:flow,...value}=host();
    expect(()=>validateHostGlobals({...value,ui:{reactFlow:flow}})).toThrow('window.__specEditor.xyflow is missing: provide the full @xyflow/react module');
  });
  it('rejects Handle and Position without the rest of xyflow',()=>{
    expect(()=>validateHostGlobals({...host(),xyflow:{Handle:xyflow.Handle,Position:xyflow.Position}})).toThrow(/window\.__specEditor\.xyflow is incomplete \(missing ReactFlow, ReactFlowProvider/);
  });
  it('requires the view registration API',()=>{
    const {api:_api,...value}=host();
    expect(()=>validateHostGlobals(value)).toThrow('window.__specEditor.api is missing');
    expect(()=>validateHostGlobals({...value,api:{registerSection(){}}})).toThrow('window.__specEditor.api is incomplete (missing registerView)');
    expect(()=>validateHostGlobals({...value,api:{registerView:true}})).toThrow('window.__specEditor.api.registerView must be a function');
  });
  it('names other missing modules and the absent global',()=>{
    expect(()=>validateHostGlobals(undefined)).toThrow('window.__specEditor is missing');
    expect(()=>validateHostGlobals({...host(),jsxRuntime:{}})).toThrow('window.__specEditor.jsxRuntime is incomplete');
    expect(()=>validateHostGlobals({...host(),ReactDOM:undefined})).toThrow('window.__specEditor.ReactDOM is missing');
    expect(()=>validateHostGlobals({...host(),React:{}})).toThrow('window.__specEditor.React is incomplete');
  });
});
