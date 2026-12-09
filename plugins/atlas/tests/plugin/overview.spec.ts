import {test,expect} from './fixtures';

test('initial overview keeps tile counts and links clear of controls and relationship labels clear of tiles',async({page})=>{
  await page.goto('/?overlays&coverage=full');
  const tiles=page.locator('[data-testid^="aspect-"]');
  await expect(tiles).toHaveCount(9);
  await expect(page.locator('.uml-count')).toHaveCount(9);
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-camera-state','ready');
  // Re-query geometry until the initial camera's intended fit has committed.
  await expect.poll(()=>page.evaluate(()=>{
    const bounds=(node:Element)=>node.getBoundingClientRect();
    const intersects=(a:DOMRect,b:DOMRect)=>a.left<b.right&&a.right>b.left&&a.top<b.bottom&&a.bottom>b.top;
    const controls=bounds(document.querySelector('.react-flow__controls')!);
    const canvas=bounds(document.querySelector('[data-testid=canvas]')!);
    return [...document.querySelectorAll('[data-testid^="aspect-"] .uml-count,[data-testid^="aspect-"] .uml-open')].flatMap(node=>{
      const r=bounds(node),id=node.closest('[data-testid]')!.getAttribute('data-testid');
      return intersects(r,controls)||r.left<canvas.left||r.right>canvas.right||r.top<canvas.top||r.bottom>canvas.bottom?[id+' '+node.className]:[];
    });
  })).toEqual([]);
  await expect(page.locator('[data-edge-label-id]')).toHaveCount(await page.getByTestId('uml-edge').count());
  expect(await page.evaluate(()=>{
    const boxes=[...document.querySelectorAll('[data-testid^="aspect-"] .uml-glyph')].map(node=>node.getBoundingClientRect());
    const canvas=document.querySelector('[data-testid=canvas]')!.getBoundingClientRect();
    return [...document.querySelectorAll('[data-edge-label-id]')].filter(node=>{const a=node.getBoundingClientRect();return a.left<canvas.left||a.right>canvas.right||a.top<canvas.top||a.bottom>canvas.bottom||boxes.some(b=>a.left<b.right&&a.right>b.left&&a.top<b.bottom&&a.bottom>b.top);}).map(node=>node.textContent);
  })).toEqual([]);
});

test('lifecycle count strips leave overview navigation actions visible',async({page})=>{
  await page.goto('/?coverage=full');
  await expect(page.getByTestId('canvas')).toHaveAttribute('data-camera-state','ready');
  await page.getByRole('button',{name:'Lifecycle status',exact:true}).click();
  await expect(page.getByTestId('tile-status')).toHaveCount(9);
  expect(await page.locator('[data-testid^="aspect-"]').evaluateAll(tiles=>tiles.flatMap(tile=>{
    const link=tile.querySelector('.uml-open')!.getBoundingClientRect(),strip=tile.querySelector('.atlas-status-count')!.getBoundingClientRect();
    const count=tile.querySelector('.uml-count')!.getBoundingClientRect(),title=tile.querySelector('.uml-name')!.getBoundingClientRect();
    const overlap=[strip,count,title].some(box=>link.left<box.right&&link.right>box.left&&link.top<box.bottom&&link.bottom>box.top);
    return overlap?[tile.getAttribute('data-testid')]:[];
  }))).toEqual([]);
});
