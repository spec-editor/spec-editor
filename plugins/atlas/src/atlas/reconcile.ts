import type {Atlas,AtlasTile,Bounds} from './model';
const bucket=(id:string)=>id.startsWith('@view:');
// Existing atlas coordinates are a spatial memory. Regrouping a large sibling
// list must not move it merely because one new member crossed a bucket boundary.
export function reconcileTiles(tiles:Record<string,AtlasTile>,roots:string[],previous:Atlas){
  const old=previous.tiles;
  function owner(values:Record<string,AtlasTile>,id:string){let parent=values[id]?.parent;const seen=new Set<string>();while(parent&&bucket(parent)&&!seen.has(parent)){seen.add(parent);parent=values[parent]?.parent;}return parent;}
  function restoreGroup(id:string){if(tiles[id]||!old[id])return;tiles[id]={...old[id],children:[],bounds:{...old[id].bounds}};const p=old[id].parent;if(p&&bucket(p))restoreGroup(p);}
  for(const tile of Object.values(tiles))if(tile.sourceId&&old[tile.id]&&owner(old,tile.id)===owner(tiles,tile.id)){
    const parent=old[tile.id].parent;if(parent&&bucket(parent))restoreGroup(parent);tile.parent=parent;
  }
  const rebuild=()=>{for(const tile of Object.values(tiles))tile.children=[];for(const tile of Object.values(tiles))if(tile.parent&&tiles[tile.parent])tiles[tile.parent].children.push(tile.id);};
  rebuild();let removed=true;while(removed){removed=false;for(const tile of Object.values(tiles))if(bucket(tile.id)&&!tile.children.length){delete tiles[tile.id];removed=true;}if(removed)rebuild();}
  function previousBounds(id:string){return previous.baseBounds?.[id]??old[id].bounds;}
  function place(id:string,stableParent:boolean){const tile=tiles[id],prior=old[id],stable=stableParent&&prior?.parent===tile.parent;
    if(stable){const bounds=previousBounds(id);tile.bounds={...bounds};if(tile.notation==='bpmnProcess'){tile.unitWidth=prior.unitWidth;tile.unitHeight=prior.unitHeight;}
      else if(prior.unitHeight!==tile.unitHeight||prior.unitWidth!==tile.unitWidth)tile.bounds.height=bounds.width/tile.unitWidth*tile.unitHeight;}
    const fixed=tile.children.filter(child=>stable&&old[child]?.parent===id),fresh=tile.children.filter(child=>!fixed.includes(child));
    for(const child of fixed)place(child,true);
    const occupied=fixed.map(child=>tiles[child].bounds);
    for(const childId of fresh){const child=tiles[childId];if(stable){const target=freeSlot(tile.bounds,occupied,child.unitWidth/child.unitHeight);fitSubtree(childId,target);}place(childId,false);occupied.push(child.bounds);}
    tile.depth=tile.parent?(tiles[tile.parent]?.depth??0)+1:0;
    // Counts are filled by the compiler on canonical nodes. View groups only
    // count their current descendants, never the retired members of a bucket.
    if(tile.viewGroup)tile.count=tile.children.reduce((sum,c)=>sum+tiles[c].count,0);
  }
  function fitSubtree(id:string,target:Bounds){const tile=tiles[id],before=tile.bounds,scale=target.width/Math.max(.000001,before.width);const adjust=(key:string)=>{const t=tiles[key],b=t.bounds;t.bounds={x:target.x+(b.x-before.x)*scale,y:target.y+(b.y-before.y)*scale,width:b.width*scale,height:b.height*scale};for(const c of t.children)adjust(c);};adjust(id);}
  for(const id of roots){if(!old[id])tiles[id].bounds.x=Math.max(previous.bounds.x+previous.bounds.width+80,tiles[id].bounds.x);place(id,true);}
}
function freeSlot(parent:Bounds,occupied:Bounds[],ratio:number):Bounds{
  const area={x:parent.x+parent.width*.05,y:parent.y+parent.height*.24,width:parent.width*.9,height:parent.height*.71},gap=Math.min(area.width,area.height)*.004;
  // Maximal empty rectangles, split only for new arrivals. Existing nodes are
  // never repacked. Small gaps remain navigable with semantic zoom.
  let spaces=[area];
  for(const b of occupied){const o={x:b.x-gap,y:b.y-gap,width:b.width+gap*2,height:b.height+gap*2};const next:Bounds[]=[];
    for(const r of spaces){const right=r.x+r.width,bottom=r.y+r.height;if(o.x>=right||o.x+o.width<=r.x||o.y>=bottom||o.y+o.height<=r.y){next.push(r);continue;}
      if(o.x>r.x)next.push({...r,width:o.x-r.x});if(o.x+o.width<right)next.push({...r,x:o.x+o.width,width:right-o.x-o.width});if(o.y>r.y)next.push({...r,height:o.y-r.y});if(o.y+o.height<bottom)next.push({...r,y:o.y+o.height,height:bottom-o.y-o.height});
    }spaces=next.filter(r=>r.width>0&&r.height>0).sort((a,b)=>Math.min(b.width,b.height*ratio)-Math.min(a.width,a.height*ratio)).slice(0,128);
  }
  const r=spaces[0]??{x:area.x,y:area.y,width:area.width*.001,height:area.height*.001};
  const width=Math.min(r.width,r.height*ratio)*.9,height=width/ratio;return {x:r.x+(r.width-width)/2,y:r.y+(r.height-height)/2,width,height};
}
