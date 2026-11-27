// Sortable / filterable tables, Chart.js charts, editable row tables, job progress.
(function(){
  function cellVal(td){ if(!td) return ''; var v=td.getAttribute('data-v'); return v!==null? parseFloat(v) : td.textContent.trim().toLowerCase(); }
  document.addEventListener('click', function(e){
    var th=e.target.closest('table.sortable th'); if(!th) return;
    var table=th.closest('table'), idx=[].indexOf.call(th.parentNode.children, th), body=table.tBodies[0];
    var asc=!th.classList.contains('asc');
    [].forEach.call(th.parentNode.children, function(x){x.classList.remove('asc','desc')});
    th.classList.add(asc?'asc':'desc');
    var rows=[].slice.call(body.rows).filter(function(r){return !r.classList.contains('total')});
    var totals=[].slice.call(body.rows).filter(function(r){return r.classList.contains('total')});
    rows.sort(function(a,b){var x=cellVal(a.cells[idx]),y=cellVal(b.cells[idx]);
      if(typeof x==='number'&&typeof y==='number') return asc?x-y:y-x;
      if(typeof x==='number') return -1; if(typeof y==='number') return 1;
      return asc? String(x).localeCompare(String(y)) : String(y).localeCompare(String(x));});
    rows.forEach(function(r){body.appendChild(r)}); totals.forEach(function(r){body.appendChild(r)});
  });
  document.addEventListener('input', function(e){
    if(!e.target.classList.contains('tfilter')) return;
    var t=document.getElementById(e.target.getAttribute('data-table')); var q=e.target.value.toLowerCase();
    [].forEach.call(t.tBodies[0].rows, function(r){ r.style.display = r.textContent.toLowerCase().indexOf(q)>=0?'':'none'; });
  });
  function money(v){ return (v>0?'+':'')+Number(v).toLocaleString(undefined,{maximumFractionDigits:0}); }
  function drawCharts(){
    if(!window.Chart) return;
    document.querySelectorAll('canvas[data-chart]').forEach(function(c){
      if(c._done) return; c._done=true;
      var cfg=JSON.parse(c.getAttribute('data-chart'));
      new Chart(c, {type:cfg.type, data:{labels:cfg.labels, datasets:cfg.datasets},
        options:{maintainAspectRatio:false, indexAxis: cfg.horizontal?'y':'x', animation:false,
          plugins:{legend:{display:cfg.datasets.length>1, position:'bottom'}, title:{display:!!cfg.title, text:cfg.title},
                   tooltip:{callbacks:{label:function(ctx){var v=ctx.parsed[cfg.horizontal?'x':'y']; return ctx.dataset.label+': '+(cfg.money?money(v):Number(v).toLocaleString(undefined,{maximumFractionDigits:1}));}}}},
          scales:{x:{stacked:cfg.stacked, ticks:{autoSkip:true, maxRotation:60}}, y:{stacked:cfg.stacked}}}});
    });
  }
  document.addEventListener('DOMContentLoaded', drawCharts);
  // editable tables: add / remove rows
  document.addEventListener('click', function(e){
    var add=e.target.closest('[data-addrow]');
    if(add){ e.preventDefault(); var t=document.getElementById(add.getAttribute('data-addrow')); var tpl=t.querySelector('tr.tpl');
      var r=tpl.cloneNode(true); r.classList.remove('tpl'); r.style.display=''; r.querySelectorAll('input,select').forEach(function(i){i.disabled=false;});
      t.tBodies[0].appendChild(r); var f=r.querySelector('input'); if(f) f.focus(); return; }
    var del=e.target.closest('[data-delrow]');
    if(del){ e.preventDefault(); del.closest('tr').remove(); }
  });
  // AI reading of a scan: this page asks the server for one step at a time (prepare page n, read page n) until done.
  // Each step is a short request, so the host's time limit is never reached; a cut connection or a gateway time-out
  // (502/504) is simply asked again – the server keeps every finished step.
  var job=document.querySelector('[data-job]');
  if(job){ var done=job.getAttribute('data-next'), url=job.getAttribute('data-step'), fails=0;
    var bar=job.querySelector('.progress>div'), txt=job.querySelector('.ptext'), retry=job.querySelector('.retry');
    function show(j){
      if(!j.total) return;
      if(j.phase==='link' && j.link_total){
        bar.style.width=(100*(j.link_done||0)/j.link_total)+'%';
        txt.textContent='Linking the ingredients to the articles with AI – batch '+Math.min((j.link_done||0)+1, j.link_total)+' of '+j.link_total+'…'+
          (j.attempts? ' (trying again: '+(j.last_error||'no answer')+')' : '');
        return;
      }
      bar.style.width=(100*(j.done||0)/j.total)+'%';
      var n=Math.min(j.next||1, j.total), w=j.unit_word||'page';
      txt.textContent=(j.phase==='read'?'Reading '+w+' '+n+' of '+j.total+' with AI…':'Preparing page '+n+' of '+j.total+'…')+
        (j.attempts? ' (trying again: '+(j.last_error||'no answer')+')' : '');
    }
    function step(){
      fetch(url, {method:'POST', credentials:'same-origin', headers:{'X-Requested-With':'fetch'}})
        .then(function(r){ if(!r.ok) throw new Error('the server answered '+r.status); return r.json(); })
        .then(function(j){
          fails=0; show(j);
          if(j.status==='done'){ window.location=done; return; }
          if(j.status==='error'){ txt.textContent='Could not read the sheet: '+j.error; job.classList.add('note','warn'); return; }
          setTimeout(step, j.busy? 4000 : (j.attempts? 3000 : 200));
        })
        .catch(function(e){
          fails++;
          if(fails>15){ txt.textContent='No answer from the server ('+e.message+'). The pages done so far are kept.'; retry.hidden=false; return; }
          txt.textContent='Connection interrupted ('+e.message+') – trying again…';
          setTimeout(step, Math.min(30000, 2000*fails));
        });
    }
    retry.querySelector('button').addEventListener('click', function(){ retry.hidden=true; fails=0; step(); });
    step();
  }
})();
