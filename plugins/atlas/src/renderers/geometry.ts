import {Position} from '@xyflow/react';
import type {Bounds} from '../atlas/model';
// Atlas owns exact world dimensions and ports. Controlled-node refreshes must
// not clear xyflow's handle bounds or depend on rounded DOM offset dimensions.
export function canvasGeometry(bounds:Bounds){return {width:bounds.width,height:bounds.height,measured:{width:bounds.width,height:bounds.height},handles:[
  {type:'source' as const,position:Position.Right,x:bounds.width,y:bounds.height/2,width:0,height:0},
  {type:'target' as const,position:Position.Left,x:0,y:bounds.height/2,width:0,height:0},
]};}
