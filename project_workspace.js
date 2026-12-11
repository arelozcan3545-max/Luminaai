/* Lumina proje çalışma alanı */
(() => {
    const dialog = document.querySelector("#project-workspace");
    const $ = id => dialog.querySelector("#pw-" + id);
    let project, generation = 0;
    const message = text => { $("status").textContent = text; };
    function option(select,value,label) { select.add(new Option(label,value)); }
    async function api(suffix="",body,blob=false) {
        if (!hasBackend()) throw Error("Sunucu bağlantısını yapılandırın.");
        const token = await getAuthToken();
        const response = await fetch(backendUrl+"/workspace"+suffix,{
            method:body?"POST":"GET",cache:"no-store",
            headers:{Authorization:"Bearer "+token,...(body?{"Content-Type":"application/json"}:{})},
            ...(body?{body:JSON.stringify(body)}:{})
        });
        if (!response.ok) {
            const detail=(await response.json().catch(()=>({}))).detail;
            throw Error(typeof detail==="string"?detail:"İşlem tamamlanamadı ("+response.status+").");
        }
        return blob?response.blob():response.json();
    }
    function render(p) {
        project=p;
        $("panel").hidden=!p;
        if (!p) return;
        const selected=new Set([...$("files").selectedOptions].map(o=>o.value));
        $("files").replaceChildren();
        for (const path of Object.keys(p.files).sort()) option($("files"),path,path);
        for(const item of $("files").options)item.selected=selected.has(item.value);
        $("folders").textContent=p.folders.join("  /  ");
        $("preview").textContent=p.files[$("files").value]?.preview || "";
        $("history").textContent=p.history.slice(-10).map(h=>new Date(h.time*1000).toLocaleString("tr-TR")+" · "+h.text).join("\n");
        $("backup").replaceChildren();
        for (const b of p.backups) option($("backup"),b.id,b.path);
        const q=p.proposal;
        $("pending").hidden=!q;
        if(q) $("diff").textContent=[q.reason,q.diff,q.kind+" · "+q.path,q.dest && "Yeni yol · "+q.dest,
            p.files[q.path] && "Önce\n"+p.files[q.path].preview,q.new && "Önerilen\n"+q.new.preview].filter(Boolean).join("\n\n");
        const a=p.agent;
        const status={running:"Çalışıyor",paused:"Duraklatıldı",cancelled:"İptal edildi",completed:"Tamamlandı"};
        $("progress").textContent=a?[status[a.status]+" · "+a.results.length+"/"+a.steps.length,
            a.goal,...a.steps.map((s,i)=>(i<a.results.length?"✓ ":"• ")+s),...a.results,a.partial,a.error].filter(Boolean).join("\n\n"):"";
        const candidates=$("candidates");
        candidates.replaceChildren();
        if(a?.role==="coder" && a.status==="completed"){
            try{
                const files=JSON.parse(a.results.at(-1)).files;
                for(const path of Object.keys(files)) option(candidates,path,path);
            } catch { /* Ajan çıktısı düz metin olarak okunabilir. */ }
        }
        $("suggestions").hidden=!candidates.length;
        $("restore-project").hidden=!p.deleted;
    }
    async function list(id) {
        const seq=++generation;
        const rows=await api();
        if(seq!==generation)return;
        $("projects").replaceChildren();
        for(const p of rows) option($("projects"),p.id,p.name+(p.deleted?" (Çöp)":""));
        if(rows.some(r=>r.id===id)) $("projects").value=id;
        await select();
    }
    async function select(){
        const seq=++generation, id=$("projects").value;
        render(null);
        if(!id)return;
        const p=await api("/"+id);
        if(seq!==generation)return;
        render(p);
        run(seq);
    }
    async function run(seq) {
        while(dialog.open && generation===seq && project?.agent?.status==="running" && !project.deleted){
            const id=project.id;
            try {
                await new Promise(r=>setTimeout(r,1500));
                if(seq!==generation)return;
                const fresh=await api("/"+id);
                if(seq!==generation)return;
                render(fresh);
            } catch(e){
                if(seq!==generation)return;
                message(e.message);
                try{const p=await api("/"+id);if(seq===generation)render(p);}catch{}
                return;
            }
        }
    }
    const act=async(op,args={})=>{
        const id=project.id,seq=++generation;
        const current=await api("/"+id);
        if(seq!==generation)return;
        // Onay yalnız kullanıcıya gösterilmiş önerinin kimliğiyle verilir.
        const revision=["pause","resume","cancel"].includes(op)?current.rev:project.rev;
        const p=await api("/"+id,{op,revision,...args});
        if(seq!==generation)return;
        render(p);message("Kaydedildi.");run(seq);
    };
    async function action(op) {
        if(op==="refresh")return list(project?.id);
        if(op==="new"){
            const name=prompt("Yeni proje adı");
            if(name){const p=await api("",{name});await list(p.id);}return;
        }
        if(!project)throw Error("Önce bir proje seçin.");
        const path=$("files").value;
        if(op==="rename"){const name=prompt("Proje adı",project.name);if(name){await act(op,{value:name});await list(project.id);}return;}
        if(op==="trash" || op==="restore-project"){await act(op);await list(project.id);return;}
        if(op==="folder"){const name=prompt("Klasör yolu");if(name)await act(op,{path:name});return;}
        if(op==="upload"){ $("upload").value="";$("upload").click();return;}
        if(op==="download"){
            if(!path)throw Error("Bir dosya seçin.");
            downloadCopy(path.split("/").pop(),await api("/"+project.id+"/download?path="+encodeURIComponent(path),null,true));return;
        }
        if(op==="load"){
            if(!path)throw Error("Bir dosya seçin.");
            const fmt=path.split(".").pop().toLowerCase();
            $("path").value=path;
            $("content").value=(project.files[path].source || ["txt","md","csv"].includes(fmt))?await (await api("/"+project.id+"/download?path="+encodeURIComponent(path),null,true)).text():project.files[path].preview;
            message("Düzenleme taslağı açıldı. Biçimli belgeler taslaktan yeniden oluşturulur.");return;
        }
        if(op==="generate" || op==="edit")return act(op,{path:$("path").value,value:$("content").value});
        if(op==="draft-download"){
            const q=project.proposal;
            if(!q?.new)throw Error("İndirilecek belge taslağı yok.");
            downloadCopy(q.path.split("/").pop(),await api("/"+project.id+"/download?path="+encodeURIComponent(q.path)+"&proposal="+q.id,null,true));return;
        }
        if(op==="move"){const dest=prompt("Yeni dosya yolu",path);if(dest)await act(op,{path,value:dest});return;}
        if(op==="delete")return act(op,{path});
        if(op==="recover"){const dest=prompt("Yedeğin kaydedileceği boş yol");if(dest)await act(op,{path:dest,token:$("backup").value});return;}
        if(op==="approve" || op==="reject"){await act(op,{token:project.proposal.id});await list(project.id);return;}
        if(op==="agent")return act(op,{role:$("role").value,value:$("goal").value,paths:[...$("files").selectedOptions].map(o=>o.value)});
        if(op==="agent-file")return act(op,{path:$("candidates").value || $("path").value,token:project.agent?.id || ""});
        if(op==="use-result"){
            $("content").value=project.agent?.results.at(-1)||"";
            if(!$("content").value)throw Error("Henüz tamamlanmış adım yok.");
            message("Son adım belge taslağına alındı.");return;
        }
        await act(op);
    }
    function guarded(fn){return (...args)=>Promise.resolve(fn(...args)).catch(e=>message(e.message));}
    dialog.addEventListener("click",guarded(e=>{const b=e.target.closest("[data-project-op]");if(b)return action(b.dataset.projectOp);}));
    $("projects").onchange=guarded(select);
    $("files").onchange=()=>{$("preview").textContent=project?.files[$("files").value]?.preview||"";};
    $("upload").onchange=guarded(async()=>{
        const f=$("upload").files[0];if(!f)return;
        if(f.size>220000)throw Error("Dosya 220.000 baytı aşıyor.");
        const path=prompt("Proje içindeki dosya yolu",f.name);if(!path)return;
        const bytes=new Uint8Array(await f.arrayBuffer());
        let binary="";for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
        await act("upload",{path,value:btoa(binary)});
    });
    dialog.onclose=()=>{generation++;render(null);$("content").value="";$("goal").value="";};
    document.querySelector("#project-launch").onclick=guarded(async()=>{dialog.showModal();message("");await list();});
})();
