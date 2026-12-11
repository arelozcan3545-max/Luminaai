"""Güvenli belge alımı ve indirilebilir belge üretimi."""
import base64
import csv
import io
from pathlib import PurePosixPath
from xml.sax.saxutils import escape

from fastapi import HTTPException
from file_processing import analyze_file, FileAnalysisError

FORMATS = {"pdf","docx","xlsx","pptx","csv","txt","md"}
MAX_FILE = 220_000


CODE = set("py js mjs ts jsx tsx html css java c cpp h cs go rs rb php kt swift sql json yaml yml toml".split())


def ingest(path, data):
    if not data or len(data) > MAX_FILE:
        raise HTTPException(413,"Proje dosyası 1–220.000 bayt olmalıdır.")
    fmt = PurePosixPath(path).suffix.lower()[1:]
    if fmt in CODE:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            raise HTTPException(415,"Kaynak dosyası UTF-8 olmalıdır.")
        if any(ord(c)<32 and c not in "\t\r\n" for c in text):
            raise HTTPException(415,"Kaynak dosyası ikili veri içeriyor.")
        return dict(data=base64.b64encode(data).decode(),preview=text[:5000],format=fmt,size=len(data),warnings=[],source=True)
    try:
        result = analyze_file(PurePosixPath(path).name, data)
    except FileAnalysisError as exc:
        raise HTTPException(exc.status_code,str(exc)) from exc
    # Tek sütunlu CSV, metin algılayıcıda TXT olarak görünebilir.
    plain_csv = path.lower().endswith(".csv") and result["format"] == "txt"
    if plain_csv:
        result["format"] = "csv"
    if result["extension_mismatch"] and not plain_csv:
        raise HTTPException(415,"Dosya uzantısı içerikle eşleşmiyor.")
    return {"data":base64.b64encode(data).decode(),"preview":result["excerpt"][:5000],
            "format":result["format"],"size":len(data),"warnings":result["warnings"][:4]}


def generate(fmt, content):
    if fmt not in (FORMATS | CODE) or not content.strip() or len(content)>24000:
        raise HTTPException(422,"Desteklenen biçimi ve en fazla 24.000 karakter içerik seçin.")
    if any(ord(c)<32 and c not in "\n\r\t" for c in content):
        raise HTTPException(422,"Belgede geçersiz kontrol karakteri var.")
    if fmt in CODE or fmt in ("txt","md"):
        return content.encode()
    lines = content.splitlines()
    out = io.BytesIO()
    if fmt in ("csv","xlsx"):
        rows = list(csv.reader(io.StringIO(content), delimiter="\t" if "\t" in content else ","))
        if len(rows)>1200 or any(len(row)>100 for row in rows):
            raise HTTPException(422,"Tablo sınırı 1.200 satır ve 100 sütundur.")
        if fmt == "csv":
            text = io.StringIO(newline="")
            writer = csv.writer(text)
            for row in rows:
                writer.writerow(["'"+v if v.lstrip().startswith(("=","+","-","@")) else v for v in row])
            return text.getvalue().encode("utf-8-sig")
        from openpyxl import Workbook
        book = Workbook()
        for r,row in enumerate(rows,1):
            for c,value in enumerate(row,1):
                cell = book.active.cell(r,c,value)
                cell.data_type = "s"
        book.save(out)
    elif fmt == "docx":
        from docx import Document
        doc = Document()
        for line in lines:
            doc.add_paragraph(line)
        doc.save(out)
    elif fmt == "pptx":
        from pptx import Presentation
        deck = Presentation()
        sections = content.split("\n---\n")
        if len(sections)>35:
            raise HTTPException(422,"Bir sunum en fazla 35 slayt içerebilir.")
        for section in sections:
            title, _, body = section.strip().partition("\n")
            slide = deck.slides.add_slide(deck.slide_layouts[1])
            slide.shapes.title.text = title
            slide.placeholders[1].text = body
        deck.save(out)
    else:
        from reportlab import rl_config
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.lib.styles import ParagraphStyle
        from reportlab.platypus import SimpleDocTemplate, Paragraph
        from pathlib import Path
        fonts = [Path("C:/Windows/Fonts/arial.ttf"),Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")]
        fonts += [Path(folder)/"Vera.ttf" for folder in rl_config.TTFSearchPath]
        font = next((f for f in fonts if f.is_file()),None)
        if font is None:
            raise HTTPException(503,"PDF yazı tipi yüklenemedi.")
        pdfmetrics.registerFont(TTFont("LuminaBelge",str(font)))
        style = ParagraphStyle("Gövde",fontName="LuminaBelge",fontSize=11,leading=15,spaceAfter=4)
        SimpleDocTemplate(out).build([Paragraph(escape(line) or "&#160;",style) for line in lines])
    return out.getvalue()

