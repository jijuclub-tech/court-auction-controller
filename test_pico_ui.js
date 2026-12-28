const fs=require('fs'),vm=require('vm'),assert=require('assert');
const html=fs.readFileSync('admin.html','utf8');
const js=html.split('<script>')[1].split('</script>')[0];
new vm.Script(js);
const ids={};
function $(id){return ids[id]??={dataset:{},value:'',replaceChildren(...items){this.items=items;this.value=items[0].value}}}
const S={};
class Option{constructor(text,value){Object.assign(this,{text,value})}}
const ui=js.slice(js.indexOf('function showPicoNumber'),js.indexOf('function drawCollectors'));
eval(ui+`
drawPicoNumbers();
const box=$('picoNumber');
assert(box.items.length===100 && $('picoReserve').disabled);
S.pico_slots=Array.from({length:100},(_,i)=>({number:i+1,state:'free',accounts:[]}));
drawPicoNumbers();
for(const n of [1,50,100]){
 box.value=String(n);showPicoNumber();assert(!$('picoReserve').disabled);
 S.pico_slots[n-1].state='used';S.pico_slots[n-1].linked=true;
 drawPicoNumbers();assert($('picoReserve').disabled);assert(box.value===String(n));
}
assert($('picoCounts').textContent.includes('97개'));
console.log('PASS',box.items.length,$('picoCounts').textContent);
`);
