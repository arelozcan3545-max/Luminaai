"""İmzalı görsel verisiyle düzenleme ve çok kipli model çıktısı."""
import base64
import io
import math
import time

import requests
from PIL import Image

import image_engine as engine
import router_catalog


def image_job(prompt, ratio, model=None, reference=None, region=None):
    started = time.monotonic()
    content = [{"type":"text","text":prompt}]
    if region:
        if not reference or not (0 <= region[0] < region[2] <= 1 and 0 <= region[1] < region[3] <= 1):
            raise engine.ImageEngineError("Düzenleme alanı geçersiz.")
        content[0]["text"] += " Edit only this normalized rectangle (left, top, right, bottom): " + str(region)
    if reference:
        with Image.open(io.BytesIO(reference)) as source:
            if source.width * source.height > 16000000:
                raise engine.ImageEngineError("Kaynak görsel çok büyük.")
            source.thumbnail((512,512))
            buf=io.BytesIO()
            source.convert("RGB").save(buf,format="JPEG",quality=93)
            image=buf.getvalue()
        content.append({"type":"image_url","image_url":{"url":"data:image/jpeg;base64,"+base64.b64encode(image).decode()}})
    try:
        if model:
            provider="openrouter"
            payload=router_catalog.completion(model,[{"role":"user","content":content}],4096,output="image",ratio=ratio)
            uri, = router_catalog.run(payload)
            if not uri.startswith("data:image/") or len(uri)>engine.MAX_DOWNLOAD_BYTES*2:
                raise ValueError()
            raw=engine._decode_base64_image(uri,provider=provider)
        elif reference:
            provider="cloudflare"
            model="@cf/black-forest-labs/flux-2-klein-4b"
            if not engine.cloudflare_account_id() or not engine.cloudflare_api_token():
                raise engine.ImageEngineError("Referanslı düzenleme için Cloudflare veya uygun bir OpenRouter modeli gerekiyor.")
            res=requests.post(engine.CLOUDFLARE_AI_URL.format(account_id=engine.cloudflare_account_id(),model=model),
                headers={"Authorization":"Bearer "+engine.cloudflare_api_token()},
                files={"prompt":(None,"Edit image 0. Preserve unrelated objects, lighting and composition. "+content[0]["text"]),
                       "input_image_0":("reference.jpg",image,"image/jpeg")},timeout=(8,100))
            res.raise_for_status()
            raw=engine._decode_base64_image(res.json()["result"]["image"],provider=provider)
        else:
            return engine.generate_image(prompt,aspect_ratio=ratio)
        with Image.open(io.BytesIO(raw)) as edited:
            if edited.width*edited.height>16000000: raise ValueError()
            mime=Image.MIME[edited.format]
            edited.load()
            if region:
                with Image.open(io.BytesIO(reference)) as source:
                    canvas=source.convert("RGBA")
                w,h=canvas.size
                box=(math.floor(region[0]*w),math.floor(region[1]*h),math.ceil(region[2]*w),math.ceil(region[3]*h))
                canvas.paste(edited.convert("RGBA").resize(canvas.size,Image.Resampling.LANCZOS).crop(box),box)
                buf=io.BytesIO()
                canvas.save(buf,format="PNG")
                raw,mime=buf.getvalue(),"image/png"
        return engine.GeneratedImage(provider=provider,model=model,image_bytes=raw,mime_type=mime,
                                     latency_ms=round((time.monotonic()-started)*1000))
    except (ValueError, KeyError, IndexError, StopIteration, OSError, requests.RequestException, engine.ProviderFailure) as exc:
        raise engine.ImageEngineError("Görsel modeli isteği tamamlayamadı. Kaynak görsel korundu.") from exc

