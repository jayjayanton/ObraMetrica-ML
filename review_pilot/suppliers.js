/* Flooring offer comparison. No scraping, cookies, persistence or inferred selling units. */
(function(root){'use strict';
const materials={ceramic:'Cerámica',porcelain:'Porcelanato',wood:'Madera natural',laminate:'Laminado',vinyl:'Vinilo / SPC',marble:'Mármol natural',other:'Otro'};
const finishes={any:'Cualquier acabado',wood:'Aspecto madera',marble:'Aspecto mármol',stone:'Aspecto piedra',plain:'Liso',other:'Otro'};
function num(x,label,min,max){if(x===''||x==null||typeof x==='boolean'||!['string','number'].includes(typeof x))throw Error('Ingresa '+label+'.');const n=Number(x);if(!Number.isFinite(n)||n<min||n>max)throw Error('Valor inválido: '+label+'.');return n}
function str(x,label,n=180){if(typeof x!=='string'||!x.trim()||x.trim().length>n)throw Error('Ingresa '+label+' válido.');return x.trim()}
function link(x){let u;try{u=new URL(str(x,'enlace HTTPS',2000))}catch{throw Error('Ingresa un enlace HTTPS directo del producto.')}if(u.protocol!=='https:'||u.username||u.password||!u.hostname.includes('.')||u.port)throw Error('Solo enlaces HTTPS de producto, sin credenciales.');return u.href}
function normalize(o,source='manual'){
 if(!o||typeof o!=='object'||Array.isArray(o))throw Error('Oferta inválida.');
 let material=o.material,finish=o.finish;
 if(!Object.hasOwn(materials,material)||!Object.hasOwn(finishes,finish)||finish==='any')throw Error('Material o acabado no reconocido.');
 if(o.currency!=='USD'||!['box','m2'].includes(o.price_unit))throw Error('Se requiere USD y una unidad de venta explícita.');
 const coverage=o.coverage_m2===''||o.coverage_m2==null?null:num(o.coverage_m2,'cobertura por caja (m²)',.0001,10000);
 if(o.price_unit==='box'&&!coverage)throw Error('La cobertura por caja es obligatoria.');
 const price=num(o.price,'precio',.01,1e7),perM2=o.price_unit==='box'?price/coverage:price;
 const observed=o.observed_at?str(o.observed_at,'fecha',64):null;
 if(observed&&!Number.isFinite(Date.parse(observed)))throw Error('Fecha de precio inválida.');
 if(source==='feed'&&!observed)throw Error('El proveedor debe indicar fecha de consulta del precio.');
 return {name:str(o.name,'nombre'),supplier:str(o.supplier,'proveedor',100),sku:typeof o.sku==='string'?o.sku.slice(0,100):'',url:link(o.url),material,finish,currency:'USD',price,price_unit:o.price_unit,coverage_m2:coverage,price_m2:perM2,observed_at:observed,source};
}
function quote(room,scale,offer,waste){if(!scale||!room?.reviewed)throw Error('Confirma escala y aprueba el ambiente.');let q=root.ObraQuantity.calculate(room,scale,{kind:'floor',waste,pack:offer.coverage_m2,price:offer.price_m2});
 // Preserve the supplier's selling unit: never multiply a rounded display price per m².
 let total=offer.price_unit==='box'?q.packages*offer.price:q.purchase*offer.price;
 return {...q,price_m2:offer.price_m2,net_cost:q.net*offer.price_m2,required_cost:q.required*offer.price_m2,cost:total};
}
function filter(offers,criteria,room,scale){let min=num(criteria.min,'precio mínimo',0,1e7),max=num(criteria.max,'precio máximo',0,1e7);if(min>max)throw Error('El precio mínimo supera al máximo.');if(!Object.hasOwn(materials,criteria.material)||!Object.hasOwn(finishes,criteria.finish))throw Error('Filtro inválido.');return offers.filter(o=>o.material===criteria.material&&(criteria.finish==='any'||criteria.finish===o.finish)&&(!criteria.supplier||criteria.supplier===o.supplier)&&o.price_m2>=min&&o.price_m2<=max).map(o=>({offer:o,quote:quote(room,scale,o,criteria.waste)})).sort((a,b)=>a.quote.cost-b.quote.cost||a.offer.price_m2-b.offer.price_m2)}
function feed(data){const list=Array.isArray(data)?data:data?.offers;if(!Array.isArray(list)||list.length>500)throw Error('Formato de catálogo no válido (máx. 500 ofertas).');const good=[],errors=[];list.forEach((o,i)=>{try{good.push(normalize(o,'feed'))}catch(e){errors.push({row:i+1,message:e.message})}});return {offers:good,errors}}
root.ObraSuppliers={materials,finishes,normalize,quote,filter,feed};if(typeof module!=='undefined')module.exports=root.ObraSuppliers;
})(typeof window!=='undefined'?window:globalThis);
