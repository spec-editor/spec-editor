/** Host-only semantic overrides; the literal fallback preserves standalone appearance. */
export function hostColor(color:string,role='color'):string {
  const hex=color==='white'?'ffffff':color==='black'?'000000':color.replace('#','');
  const full=hex.length<=4?[...hex].map(c=>c+c).join(''):hex;
  const [r,g,b]=[0,2,4].map(i=>parseInt(full.slice(i,i+2),16)/255);
  const max=Math.max(r,g,b),min=Math.min(r,g,b),chroma=max-min;
  const light=(max+min)/2;
  let token:string;
  if(role.includes('shadow')||full.length===8)token='shadow';
  else if(role.startsWith('background'))token=light>.97?'surface':light>.8?'input':light<.25?'background':'accent';
  else if(role.includes('border')||role==='outline')token=chroma>.25&&light<.65?'accent':light>.8?'border-subtle':'border';
  else if(light>.97)token='on-accent';
  else if(chroma>.2&&r>g*1.25)token=g>b*1.25?'warn':'fail';
  else if(chroma>.2&&g>r*1.3&&g>b*1.15)token='ok';
  else if(chroma>.25)token='accent';
  else token=light<.4?'text':light<.58?'secondary':light<.7?'muted':'dim';
  return `var(--atlas-host-${token},${color})`;
}
