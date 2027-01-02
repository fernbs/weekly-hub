"""A mobile, single-column copy of every validated briefing for the email."""
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape


def parts(story):
    return [("Qué ha pasado y los datos"," ".join([story["que_paso"],*story.get("datos",[])])),
            ("Qué dicen esos datos",story["lectura"]), ("Conclusión",story["conclusion"])]


def pdf(stories,day):
    from reportlab.pdfgen.canvas import Canvas
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph
    from reportlab.lib.styles import ParagraphStyle

    root = Path("/usr/share/fonts/truetype/dejavu")
    fonts = [root/"DejaVuSans.ttf",root/"DejaVuSans-Bold.ttf"]
    if not all(p.is_file() for p in fonts):
        fonts = [Path("/System/Library/Fonts/Supplemental")/x for x in ("Arial.ttf","Arial Bold.ttf")]
    for name,file in zip(("Body","Bold"),fonts):
        pdfmetrics.registerFont(TTFont(name,str(file)))
    stream = BytesIO()
    w,h,margin = 380,650,23
    width = w-2*margin
    canvas = Canvas(stream,pagesize=(w,h),pageCompression=1)
    canvas.setTitle(f"La Guía Ferlín · {day:%d/%m/%Y} · {len(stories)} noticias")
    canvas.setAuthor("La Guía Ferlín")
    ink,muted,teal = "#12273B","#455E72","#006D68"

    for i,story in enumerate(stories,1):
        for size in (14,13,12,11,10,9):
            def block(text,bold,pt,color,space):
                style = ParagraphStyle("block",fontName="Bold" if bold else "Body",
                                       fontSize=pt,leading=pt*1.35,textColor=color)
                para = Paragraph(escape(text.replace("\u2011","-")),style)
                return para,para.wrap(width,h)[1],space
            blocks = [block(story["title"],True,size+4,ink,19)]
            for label,content in parts(story):
                blocks.extend([block(label,True,10,teal,4),block(content,False,size,ink,13)])
            if sum(height+space for _,height,space in blocks)<=h-126:
                break
        else:
            raise ValueError("Briefing too long for a single page")
        ref = f"article{i}"
        canvas.bookmarkPage(ref)
        canvas.addOutlineEntry(f'{i} · {story["title"]}',ref)
        canvas.setFillColor("#FFFFFF")
        canvas.rect(0,0,w,h,fill=1,stroke=0)
        canvas.setFillColor(ink)
        canvas.rect(0,h-40,w,40,fill=1,stroke=0)
        canvas.setFillColor("#FFFFFF")
        canvas.setFont("Bold",11)
        canvas.drawString(margin,h-25,"LA GUÍA FERLÍN")
        canvas.setFont("Body",10)
        canvas.drawRightString(w-margin,h-25,f"{day:%d/%m/%Y}    ·    {i} / {len(stories)}")
        canvas.setFillColor(muted)
        canvas.setFont("Bold",10)
        canvas.drawString(margin,h-64,story.get("source","La Guía Ferlín").upper())
        y = h-78
        for para,height,space in blocks:
            y -= height
            para.drawOn(canvas,margin,y)
            y -= space
        canvas.setStrokeColor("#D7E3EB")
        canvas.line(margin,43,w-margin,43)
        canvas.setFillColor(teal)
        canvas.setFont("Bold",11)
        canvas.drawString(margin,20,"Leer el artículo original  ›")
        if story["url"].startswith(("https://","http://")):
            canvas.linkURL(story["url"],(margin,10,w-margin,41),relative=0)
        canvas.showPage()
    canvas.save()
    return stream.getvalue()


def attachment(articles,day):
    stories = [s for s in articles if all(s.get(k) for k in ("que_paso","lectura","conclusion"))]
    if not stories:
        return None
    name = f"Guia-Ferlin-{day:%Y-%m-%d}"
    try:
        return name+".pdf",pdf(stories,day)
    except Exception as exc:
        # Fonts or the PDF dependency may be unavailable. Still send all the text.
        print("::warning::Using plain text for the full edition",type(exc).__name__)
        rows = [f"La Guía Ferlín · {day:%d/%m/%Y}"]
        for i,s in enumerate(stories,1):
            rows.append(f'{i}. {s.get("source","La Guía Ferlín")} · {s["title"]}')
            rows.extend(label+"\n"+text for label,text in parts(s))
            rows.append(s["url"])
        return name+".txt","\n\n".join(rows).encode("utf-8")
