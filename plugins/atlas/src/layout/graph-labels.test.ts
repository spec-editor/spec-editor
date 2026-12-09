import {expect,it} from 'vitest';
import {placeGraphLabels} from './graph-labels';
it('moves long labels out of narrow gaps without colliding with tiles or other labels',()=>{
  const obstacles=[{x:0,y:0,width:200,height:140},{x:240,y:0,width:200,height:140},{x:0,y:190,width:200,height:140}];
  const requests=['first','parallel','cross-aspect'].map(id=>({id,points:[{x:200,y:70},{x:220,y:70},{x:240,y:70}],width:150,height:24}));
  const positions=placeGraphLabels(requests,obstacles,4);
  expect(positions.size).toBe(3);
  const boxes=[...positions.values()].map(p=>({x:p.x-75,y:p.y-12,width:150,height:24}));
  const overlaps=(a:typeof obstacles[number],b:typeof obstacles[number])=>a.x<b.x+b.width&&a.x+a.width>b.x&&a.y<b.y+b.height&&a.y+a.height>b.y;
  for(const box of boxes)expect(obstacles.some(obstacle=>overlaps(box,obstacle))).toBe(false);
  for(let i=0;i<boxes.length;i++)for(let j=0;j<i;j++)expect(overlaps(boxes[i],boxes[j])).toBe(false);
});
