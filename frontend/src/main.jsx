import React, {useEffect,useRef,useState} from 'react';
import {createRoot} from 'react-dom/client';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import './style.css';

const request=async(path,body,method=body===undefined?'GET':'POST')=>{
 const options={method,...(body===undefined?{}:{headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})};
 const response=await fetch('/api'+path,options);
 if(!response.ok){
  const error=await response.json().catch(()=>({}));
  throw Error(typeof error.detail==='string'?error.detail:'Request failed');
 }
 return response.json();
};
const fmt=n=>Number(n).toLocaleString();
const rectangle=(a,b)=>[[a[0],a[1]],[a[0],b[1]],[b[0],b[1]],[b[0],a[1]]];
const statusName=s=>({paused:'Paused',running:'Collecting',completed:'Complete',error:'Needs attention',pausing:'Pausing',stopping:'Stopping',stopped:'Stopped'}[s]||s);
function MapView({polygon,setPolygon,draw,setDraw,centers,places}){
 const node=useRef(null), map=useRef(null), layer=useRef(null), points=useRef(null), temp=useRef([]), drawRef=useRef(draw), setter=useRef(setPolygon), drawSetter=useRef(setDraw);
 drawRef.current=draw; setter.current=setPolygon; drawSetter.current=setDraw;
 useEffect(()=>{
  const m=L.map(node.current,{zoomControl:false}).setView([23.9999,90.4203],12);
  map.current=m; L.control.zoom({position:'bottomright'}).addTo(m);
  L.tileLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png',{maxZoom:19,attribution:'&copy; OpenStreetMap contributors'}).addTo(m);
  layer.current=L.layerGroup().addTo(m); points.current=L.layerGroup().addTo(m);
  m.on('click',e=>{
   const p=[e.latlng.lat,e.latlng.lng];
   if(drawRef.current==='rectangle'){
    if(!temp.current.length){temp.current=[p];setter.current([p]);}else{setter.current(rectangle(temp.current[0],p));temp.current=[];drawSetter.current('');}
   }else if(drawRef.current==='polygon'){
    temp.current=[...temp.current,p];setter.current(temp.current);
   }
  });
  return()=>m.remove();
 },[]);
 useEffect(()=>{temp.current=[];if(map.current)map.current.getContainer().style.cursor=draw?'crosshair':''},[draw]);
 useEffect(()=>{const g=layer.current;if(!g)return;g.clearLayers();if(polygon.length>=3)L.polygon(polygon,{color:'#19766c',weight:2,fillOpacity:.14}).addTo(g);else if(polygon.length)L.polyline(polygon,{color:'#19766c',weight:2}).addTo(g);polygon.forEach(p=>L.circleMarker(p,{radius:4,color:'#19766c',fillOpacity:1}).addTo(g));centers.forEach(p=>L.circleMarker(p,{radius:2,color:'#19766c',weight:1,fillOpacity:.6}).addTo(g));},[polygon,centers]);
 useEffect(()=>{const g=points.current;if(!g)return;g.clearLayers();places.forEach(p=>{let elm=document.createElement('span');elm.textContent=p.name;L.circleMarker([p.latitude,p.longitude],{radius:5,color:'#fff',weight:1,fillColor:'#d47b35',fillOpacity:1}).bindTooltip(elm).addTo(g)})},[places]);
 return <div className="map-wrap"><div ref={node} className="map"/><div className="map-tools"><button onClick={()=>{setPolygon([]);setDraw('rectangle')}} className={draw==='rectangle'?'active':''}>▧ Rectangle</button><button onClick={()=>{setPolygon([]);setDraw('polygon')}} className={draw==='polygon'?'active':''}>◇ Polygon</button>{draw==='polygon'&&<button disabled={polygon.length<3} onClick={()=>setDraw('')}>Finish</button>}<button onClick={()=>{setPolygon([]);setDraw('')}}>Clear</button><button disabled={polygon.length<2} onClick={()=>map.current.fitBounds(L.latLngBounds(polygon),{padding:[20,20]})}>Fit</button></div>{draw&&<div className="map-hint">{draw==='rectangle'?'Click opposite corners of your area.':'Click vertices, then select Finish.'}</div>}</div>
}
function App(){
 const [polygon,setPolygon]=useState([]),[draw,setDraw]=useState(''),[name,setName]=useState('Gazipur mosques'),[keywords,setKeywords]=useState('Mosque, Masjid, মসজিদ'),[size,setSize]=useState(500),[mode,setMode]=useState('google'),[estimate,setEstimate]=useState(null),[error,setError]=useState(''),[estimateError,setEstimateError]=useState(''),[jobs,setJobs]=useState([]),[id,setId]=useState(null),[job,setJob]=useState(null),[places,setPlaces]=useState([]),[total,setTotal]=useState(0),[page,setPage]=useState(0),[busy,setBusy]=useState(false),[refresh,setRefresh]=useState(0);
 const payload={name,polygon,size:Number(size),keywords:keywords.split(',').map(k=>k.trim()).filter(Boolean),mode};
 useEffect(()=>{setEstimate(null);setEstimateError('');if(polygon.length<3||draw)return;let current=true;const t=setTimeout(()=>request('/estimate',payload).then(x=>{if(current)setEstimate(x)}).catch(e=>{if(current)setEstimateError(e.message)}),250);return()=>{current=false;clearTimeout(t)}},[polygon,draw,keywords,size]);
 useEffect(()=>{
  let live=true,timer;
  const sync=async()=>{
   try{
    const data=await request('/jobs');
    if(!live)return;
    setJobs(data);
    setJob(data.find(j=>j.id===id)||null);
    const out=id?await request('/jobs/'+id+'/places?offset='+page*50+'&limit=50'):{items:[],total:0};
    if(!live)return;
    setPlaces(out.items);
    setTotal(out.total);
    if(page>0&&page*50>=out.total)setPage(Math.max(0,Math.ceil(out.total/50)-1));
   }catch(e){if(live)setError(e.message)}
   finally{if(live)timer=setTimeout(sync,1500)}
  };
  sync();
  return()=>{live=false;clearTimeout(timer)};
 },[id,page,refresh]);
 const create=async()=>{setError('');setBusy(true);try{const j=await request('/jobs',payload);setId(j.id);setPage(0);setJob(j);setPlaces([]);setTotal(0);await request('/jobs/'+j.id+'/resume',{});setJobs(await request('/jobs'))}catch(e){setError(e.message)}finally{setBusy(false)}};
 const act=async(a)=>{setError('');setBusy(true);try{await request('/jobs/'+id+'/'+a,{});setJob(await request('/jobs/'+id))}catch(e){setError(e.message)}finally{setBusy(false)}};
 const review=async(place,status)=>{
  if(status==='deleted'&&!window.confirm('Delete '+place.name+' from every survey that contains it?'))return;
  setError('');setBusy(true);
  const path='/jobs/'+id+'/places/'+place.id;
  try{
   if(status==='deleted')await request(path,undefined,'DELETE');
   else await request(path,{status},'PATCH');
   setRefresh(current=>current+1);
  }catch(e){setError(e.message)}finally{setBusy(false)}
 };
 const select=j=>{setId(j.id);setJob(j);setPage(0);setPlaces([]);setTotal(0);setPolygon(j.polygon);setDraw('');setName(j.name);setSize(j.size);setKeywords(j.keywords.join(', '));setMode(j.mode)};
 const progress=job?.total?Math.round(job.completed/job.total*100):0, active=job&&['running','pausing','stopping'].includes(job.status), anyActive=jobs.some(j=>j.local_worker);
 return <div className="shell"><header><div className="brand"><div className="logo">⌖</div><div><h1>GeoScraper</h1><span>Local geographic data collector</span></div></div><div className="local"><i/> Local workspace</div></header>
 <main><div className="heading"><div><h2>Survey workspace</h2><p>Select an area, configure searches, and review collected locations.</p></div>{job&&<span className={'status '+job.status}>{statusName(job.status)}</span>}</div>
 {error&&<div className="alert" role="alert">{error}<button onClick={()=>setError('')}>Dismiss</button></div>}
 <div className="layout">
 <section className="panel map-panel"><div className="panel-head"><h3>Search area</h3><span>Area selection only · OpenStreetMap</span></div><MapView polygon={polygon} setPolygon={setPolygon} draw={draw} setDraw={setDraw} centers={estimate?.centers||[]} places={places}/><div className="map-footer"><span><i className="legend green"/> Search centers</span><span><i className="legend orange"/> Collected places (current page)</span><span>{polygon.length>=3&&!draw?'Area selected':'Draw an area to begin'}</span></div></section>
 <section className="panel settings"><div className="panel-head"><h3>Survey settings</h3></div><label>Survey name<input value={name} onChange={e=>setName(e.target.value)} maxLength={100}/></label><label>Keywords<input value={keywords} onChange={e=>setKeywords(e.target.value)}/><small>Separate terms with commas.</small></label><label>Grid size<select value={size} onChange={e=>setSize(Number(e.target.value))}>{[100,250,500,750,1000,1500,2000,5000].map(m=><option key={m} value={m}>{m>=1000?m/1000+' km':m+' m'}</option>)}</select></label><label>Source<select value={mode} onChange={e=>setMode(e.target.value)}><option value="google">Google Maps (browser)</option><option value="demo">Demo (synthetic test data)</option></select></label>
 <div className="estimate"><div><span>Grid cells</span><b>{estimate?.cells??'—'}</b></div><div><span>Searches</span><b>{estimate?.queries??'—'}</b></div></div>{estimateError&&<small className="danger">{estimateError}</small>}<small>{mode==='demo'?'Demo results are not real mosque listings.':'Only collect data you have permission to use. A visible browser will open; blocked sessions stop without bypass.'}</small>
 <button className="primary" disabled={busy||anyActive||!estimate||!!draw||!name.trim()} onClick={create}>{mode==='demo'?'Start demo survey':'Start collection'}</button>
 </section>
 </div>
 <section className="panel progress-panel"><div className="panel-head"><h3>{job?job.name:'Collection progress'}</h3>{job&&<span className="muted">{job.mode==='demo'?'Synthetic demo':'Google Maps'}</span>}</div><div className="stat-grid">{[['Collected',job?.collected],['Duplicates',job?.duplicates],['Outside area',job?.outside],['Category filtered',job?.filtered],['Searches processed',job?job.completed+' / '+job.total:undefined]].map(([k,v])=><div key={k}><span>{k}</span><b>{v??'—'}</b></div>)}</div><div className="progress-row"><div className="track"><div style={{width:progress+'%'}}/></div><b>{progress}%</b></div><div className="progress-bottom"><span>{job?.message||'No survey selected.'}</span><div className="actions">{active?<><button disabled={busy||job.status!=='running'} onClick={()=>act('pause')}>Pause</button><button disabled={busy||job.status!=='running'} onClick={()=>act('stop')}>Stop</button></>:job&&job.status!=='completed'?<button disabled={busy||anyActive} onClick={()=>act('resume')}>Resume</button>:null}</div></div></section>
 <section className="panel results">
  <div className="panel-head"><div><h3>Collected locations</h3><span>{fmt(total)} records{job?.mode==='demo'?' · synthetic demo':''}</span></div><div className="actions">{job&&<><a className="button" href={'/api/jobs/'+id+'/export/csv'} aria-label="Download this survey as CSV">CSV ↓</a><a className="button" href={'/api/jobs/'+id+'/export/json'} aria-label="Download this survey as JSON">JSON ↓</a></>}</div></div>
  <div className="table-scroll"><table><thead><tr><th>Name</th><th>Latitude</th><th>Longitude</th><th>Address</th><th>Source</th><th>Review</th></tr></thead><tbody>
   {places.length?places.map(p=><tr key={p.id}>
    <td>{p.name}{p.category&&<small className="category">{p.category}</small>}</td>
    <td className="mono">{p.latitude.toFixed(7)}</td><td className="mono">{p.longitude.toFixed(7)}</td><td>{p.address||'—'}</td>
    <td>{p.url?<a href={p.url} target="_blank" rel="noreferrer">Maps ↗</a>:job?.mode==='demo'?'Demo':'—'}</td>
    <td><div className="review"><span className={'status '+(p.review_status==='verified'?'completed':'')}>{p.review_status==='verified'?'Verified':'Pending'}</span>
     <button disabled={busy} onClick={()=>review(p,p.review_status==='verified'?'pending':'verified')}>{p.review_status==='verified'?'Mark pending':'Verify'}</button>
     <button className="danger" disabled={busy} onClick={()=>review(p,'deleted')}>Delete</button>
    </div></td>
   </tr>):<tr><td colSpan="6" className="empty">No locations collected yet.</td></tr>}
  </tbody></table></div>
  <div className="pagination"><button disabled={!page} onClick={()=>setPage(p=>p-1)}>Previous</button><span>{total?Math.min(page*50+1,total):0}–{Math.min(total,(page+1)*50)} of {total}</span><button disabled={(page+1)*50>=total} onClick={()=>setPage(p=>p+1)}>Next</button></div>
  <div className="panel-head combined-export"><h3>All verified mosques</h3><div className="actions"><a className="button" href="/api/export/verified/csv" aria-label="Download all verified mosques as CSV">CSV ↓</a><a className="button" href="/api/export/verified/json" aria-label="Download all verified mosques as JSON">JSON ↓</a></div></div>
 </section>
 <section className="panel history"><div className="panel-head"><h3>Saved surveys</h3><span>Shared via MongoDB</span></div>{jobs.length?jobs.map(j=><button className={'job-row '+(id===j.id?'selected':'')} key={j.id} onClick={()=>select(j)}><div><b>{j.name}</b><small>{j.mode==='demo'?'Demo':'Google Maps'} · {j.completed}/{j.total} searches · {j.collected} places</small></div><span className={'status '+j.status}>{statusName(j.status)}</span></button>):<div className="empty">No saved surveys.</div>}</section>
 </main><footer>GeoScraper · Local app · Shared survey data via MongoDB</footer></div>
}
createRoot(document.getElementById('root')).render(<App/>);
