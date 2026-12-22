"""Structured document, ebook and mail conversions, with explicit reflow routes."""

from __future__ import annotations

import html
import io
import mailbox
import os
import re
import shutil
import zipfile
from dataclasses import replace
from email import policy
from email.parser import BytesParser
from pathlib import Path

from ..detect import CODECS
from ..domain import Context, Field, Problem, Route, page_indices, phase
from ..process import env_for_child, run
from ..safety import MAX_TEXT, check_size, check_zip
from . import books

ENGINES = {"document", "office", "office-pages", "doc-images"}
READERS = {
    "md": "markdown",
    "html": "html",
    "docx": "docx",
    "docm": "docx",
    "odt": "odt",
    "ott": "odt",
    "rtf": "rtf",
    "epub": "epub",
    "fb2": "fb2",
    "pptx": "pptx",
    "pptm": "pptx",
    "dotx": "docx",
    "dotm": "docx",
    "ppsx": "pptx",
    "ppsm": "pptx",
    "potx": "pptx",
    "tex": "latex",
    "rst": "rst",
    "org": "org",
    "adoc": "asciidoc",
    "textile": "textile",
    "docbook": "docbook",
    "typ": "typst",
    "wiki": "mediawiki",
    "man": "man",
    "muse": "muse",
    "ipynb": "ipynb",
    "djot": "djot",
    "t2t": "t2t",
    "dokuwiki": "dokuwiki",
    "jira": "jira",
    "pod": "pod",
    "opml": "opml",
    "haddock": "haddock",
    "ris": "ris",
    "bib": "bibtex",
    "bibtex": "bibtex",
    "biblatex": "biblatex",
}
WRITERS = {
    "docx": "docx",
    "md": "gfm",
    "html": "html5",
    "odt": "odt",
    "rtf": "rtf",
    "epub": "epub3",
    "pptx": "pptx",
    "fb2": "fb2",
    "rst": "rst",
    "tex": "latex",
    "adoc": "asciidoc",
    "org": "org",
    "textile": "textile",
    "typ": "typst",
    "wiki": "mediawiki",
    "docbook": "docbook",
    "tei": "tei",
    "jats": "jats",
    "djot": "djot",
    "opml": "opml",
    "icml": "icml",
    "ipynb": "ipynb",
    "bbcode": "bbcode",
    "texi": "texinfo",
    "muse": "muse",
    "jira": "jira",
}
NAMES = {
    "docx": "Word document",
    "txt": "Plain text",
    "md": "Markdown",
    "html": "HTML",
    "odt": "OpenDocument text",
    "epub": "EPUB ebook",
    "fb2": "FictionBook",
    "pptx": "PowerPoint",
    "rtf": "Rich text",
    "rst": "reStructuredText",
    "tex": "LaTeX",
    "adoc": "AsciiDoc",
    "org": "Org mode",
    "typ": "Typst",
    "wiki": "MediaWiki",
    "ipynb": "Jupyter notebook",
    "docbook": "DocBook",
}
OFFICE = {
    "document": ("docx", "odt", "pdf", "rtf", "doc", "txt"),
    "table": ("xlsx", "ods", "pdf", "xls"),
    "slides": ("pptx", "odp", "pdf", "ppt"),
    "drawing": ("pdf",),
    "iwork": ("pdf",),
}
OFFICE_FORMATS = set(
    "doc docx dotx odt ott rtf xls xlsx xltx ods ots ppt pptx ppsx potx odp otp odg otg "
    "pages key numbers wps wpd sxw sxc sxi sxd stw sdw sdc sdd abw hwp lwp".split()
)
REFLOW = "Reflows text and structure. Layout, fields, fonts, images or embedded objects may change."
EXTRACT = "Text only. Formatting, images and embedded content are excluded."
PDF_EXTRACT = (
    "Extracts the text layer in reading order. Tables and layout may change. Use OCR for scanned pages."
)


def can_open_office(info):
    return info.fmt in OFFICE_FORMATS and info.kind in OFFICE and not info.details.get("macros")


def bridge_target(info):
    """Use a supported OOXML intermediate only if a direct structured reader is absent."""
    if not can_open_office(info) or info.fmt in READERS:
        return ""
    if info.fmt in {"pages", "key"}:
        return "docx" if info.fmt == "pages" else "pptx"
    return {"document": "docx", "slides": "pptx"}.get(info.kind, "")


def readable(info, tools):
    if info.kind in ("text", "pdf", "mail", "fixed") or info.fmt in books.INPUTS or info.fmt == "hwpx":
        return True
    reader = READERS.get(info.fmt) or (tools.get("soffice") and bridge_target(info))
    return bool(reader and tools.get("pandoc") and reader in tools["readers"])


def routes(info, tools):
    if can_open_office(info):
        family = {"pages": "document", "key": "slides", "numbers": "table"}.get(info.fmt, info.kind)
        need = (
            ""
            if tools.get("soffice")
            else "Install LibreOffice and refresh Engines to use native Office export."
        )
        for ext in OFFICE[family]:
            if ext != info.fmt:
                yield Route(
                    "office",
                    ext,
                    f"{ext.upper()} · LibreOffice",
                    "Office",
                    "Native Office export with macros disabled. Fonts, links and fields may change.",
                    requires=need,
                )
        yield Route(
            "office-pages",
            "zip",
            "Page images · Office layout",
            "Image",
            "Uses LibreOffice print layout, then renders selected pages as pictures. Check fonts and page breaks.",
            requires=need,
        )
    if not readable(info, tools):
        return
    yield Route(
        "document", "txt", "Plain text", "Document", PDF_EXTRACT if info.kind == "pdf" else EXTRACT
    )
    yield Route(
        "document",
        "pdf",
        "PDF · reflow",
        "Document",
        PDF_EXTRACT
        if info.kind == "pdf"
        else "Reflows content for print. External images and active content are excluded.",
    )
    for ext, writer in WRITERS.items():
        if ext not in {"docx", "md", "html"} and (
            not tools.get("pandoc") or writer not in tools["writers"]
        ):
            continue
        category = (
            "Ebook"
            if ext in ("epub", "fb2")
            else "Document"
            if ext in ("docx", "odt", "rtf", "pptx")
            else "Markup"
        )
        yield Route(
            "document",
            ext,
            NAMES.get(ext, ext.upper()),
            category,
            PDF_EXTRACT if info.kind == "pdf" else REFLOW,
        )
    if info.kind != "pdf":
        yield Route(
            "doc-images",
            "zip",
            "Page images · reflow",
            "Image",
            "Renders printable text and tables as a ZIP of PNG files.",
        )


def input_fields(info):
    if info.fmt == "hwpx" and info.details["sections"] > 1:
        yield Field(
            "sections",
            "Sections",
            "",
            hint=f"All {info.details['sections']} sections, or a range like 1, 3-6",
        )
    if info.fmt == "scc" and info.kind == "subtitle":
        yield Field(
            "scc_channel", "SCC caption channel", 1, [(1, "CC1"), (2, "CC2")], section="Broadcast"
        )
        yield Field(
            "scc_parity",
            "Check SCC parity",
            True,
            section="Broadcast",
            hint="Disable only to recover captions from a source with missing or damaged parity.",
        )
    if info.fmt == "stl" and info.kind == "subtitle" and info.details.get("programme_start"):
        yield Field(
            "programme_time",
            "STL time origin",
            True,
            [(True, "Programme start"), (False, "Original clock")],
            section="Timing",
            hint="Subtract the recorded programme start from all cue times.",
        )
    if info.kind in ("pdf", "fixed"):
        yield Field("pages", "Pages", "", hint="All, or a range like 1, 3-6")
    if info.details.get("encoding") and info.fmt not in {"rtf", "eml", "mbox"}:
        yield Field(
            "input_encoding",
            "Read text as",
            "",
            [("", f"Detected · {info.details['encoding']}")] + [(v, v.upper()) for v in CODECS],
            section="Text",
        )


def output_fields(ext):
    if ext == "pptx":
        yield Field(
            "slide_level",
            "Start slides at",
            0,
            [(0, "Automatic"), *((i, f"Heading {i}") for i in range(1, 7))],
            hint="Higher-level headings become section slides",
            section="Document",
        )
    if ext == "txt":
        yield Field(
            "encoding", "Output encoding", "utf-8", [(v, v.upper()) for v in CODECS], section="Text"
        )
        yield Field(
            "newline", "Line endings", "lf", [("lf", "LF"), ("crlf", "CRLF · Windows")], section="Text"
        )
    if ext in {"pdf", "docx", "html", "epub", "fb2", "pptx", "odt"}:
        yield Field("title", "Document title", "", hint="Optional title", section="Document")
    if ext == "pdf":
        yield Field(
            "page_size",
            "Paper",
            "A4",
            [("A4", "A4"), ("Letter", "US Letter"), ("Legal", "US Legal")],
            section="Document",
        )
        yield Field("font_size", "Text size (pt)", 11, bounds=(6, 48), section="Document")


def fields(info, route, tools):
    if route.engine == "office":
        return
    if route.engine == "office-pages":
        from . import pdf

        yield from pdf.fields(info, replace(route, engine="pdf-pages"), tools)
        return
    yield from input_fields(info)
    if route.engine == "doc-images":
        yield Field("dpi", "Resolution (dpi)", 150, bounds=(36, 450))
    else:
        yield from output_fields(route.target)


def read_string(info, options):
    check_size(info.file)
    charset = options.get("input_encoding") or info.details.get("encoding") or "utf-8-sig"
    try:
        return info.file.read_text(encoding=charset)
    except UnicodeError as exc:
        raise Problem(
            "Text decoding failed. Choose the input character encoding manually.", "encoding", str(exc)
        ) from exc


def clean_html(raw: str) -> str:
    """Allow only static formatting. No URL fetch, event handler or external CSS."""
    from lxml import etree
    from lxml import html as lh

    if not raw.strip():
        return ""
    parser = lh.HTMLParser(no_network=True, recover=True, huge_tree=False)
    doc = lh.fragment_fromstring(raw, create_parent="div", parser=parser)
    allowed = set(
        "div p pre code b em strong i u ol ul li h1 h2 h3 h4 h5 h6 blockquote table colgroup col tr th td "
        "thead tbody tfoot br hr sub sup a span s strike del ins dd dt dl small kbd samp var caption "
        "figure figcaption section main mark cite q abbr article time".split()
    )
    for elem in list(doc.iterdescendants()):
        if not isinstance(elem.tag, str):
            if elem.getparent() is not None:
                elem.drop_tree()
            continue
        if elem.tag in {
            "script",
            "style",
            "iframe",
            "object",
            "embed",
            "svg",
            "link",
            "form",
            "meta",
            "base",
            "head",
        }:
            elem.drop_tree()
            continue
        if elem.tag not in allowed:
            elem.drop_tag()
            continue
        for key in list(elem.attrib):
            val = elem.attrib[key]
            if key == "href" and elem.tag == "a" and re.match(r"^(?:https?://|mailto:|#)", val, re.I):
                continue
            if key in {"colspan", "rowspan", "start"} and val.isdigit() and len(val) < 4:
                continue
            if key == "dir" and val in {"ltr", "rtl", "auto"}:
                continue
            if key == "id" and re.fullmatch(r"[\w.-]+", val):
                continue
            del elem.attrib[key]
    return etree.tostring(doc, encoding="unicode", method="html")


def plain_html(text):
    return "\n".join(
        '<p dir="auto">' + html.escape(line).replace("\n", "<br>") + "</p>"
        for line in text.replace("\r\n", "\n").split("\n\n")
    )


def render_pdf(path: Path, markup: str, settings: dict):
    """Shape multilingual text with Qt and embed font subsets. No resource loader."""
    if os.name == "nt":
        os.environ["QT_QPA_PLATFORM"] = "windows"
    else:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QMarginsF
    from PySide6.QtGui import (
        QFontDatabase,
        QGuiApplication,
        QPageLayout,
        QPageSize,
        QPdfWriter,
        QTextDocument,
    )

    class StaticText(QTextDocument):
        def loadResource(self, kind, url):
            return None

    app = QGuiApplication.instance() or QGuiApplication(["Universal Converter"])
    if not QFontDatabase.families():
        raise Problem("No fonts available to the PDF renderer. Check system fonts.", "dependency")
    writer = QPdfWriter(str(path))
    writer.setResolution(144)
    writer.setPageSize(QPageSize(getattr(QPageSize.PageSizeId, settings.get("page_size", "A4"))))
    writer.setPageMargins(QMarginsF(17, 16, 17, 16), QPageLayout.Unit.Millimeter)
    writer.setTitle(settings.get("title", ""))
    writer.setCreator("Universal Converter")
    doc = StaticText()
    font = app.font()
    font.setFamily("Segoe UI" if os.name == "nt" else "sans-serif")
    font.setPointSize(settings.get("font_size", 11))
    doc.setDefaultFont(font)
    doc.setDefaultStyleSheet(
        "h1,h2,h3 {color:#182b42} td, th {padding:4px;border:1px solid #cdd3db} "
        "p {margin:0 0 7pt} pre {white-space:pre-wrap} table {border-collapse:collapse}"
    )
    title = settings.get("title", "")
    doc.setHtml(("<h1>" + html.escape(title) + "</h1>" if title else "") + markup)
    doc.print_(writer)
    del writer


def mail_items(info):
    check_size(info.file)
    parser = BytesParser(policy=policy.default)
    if info.fmt == "eml":
        with info.file.open("rb") as f:
            yield parser.parse(f)
    else:
        box = mailbox.mbox(info.path, factory=parser.parse, create=False)
        try:
            yield from box
        finally:
            box.close()


def read_mail(info):
    from lxml import html as lh

    if info.fmt == "msg":
        from .attachments import msg_text

        return msg_text(info)

    result = []
    for msg in mail_items(info):
        headers = [f"{key}: {msg[key]}" for key in ("Subject", "From", "To", "Date") if key in msg]
        body = msg.get_body(preferencelist=("plain", "html"))
        content = body.get_content() if body else ""
        if content and body.get_content_type() == "text/html":
            content = lh.fromstring(clean_html(content)).text_content()
        result.append("\n".join(headers) + "\n\n" + content)
    return "\n\n-----\n\n".join(result)


def pandoc(c, writer, destination=None, plain=None):
    if plain is None and (target := bridge_target(c.info)):
        c = office_intermediate(c, target)
    reader = READERS.get(c.info.fmt)
    stdin, sources = None, []
    if plain is not None:
        reader = "html"
        stdin = plain_html(plain).encode()
    elif c.info.fmt == "hwpx":
        from .hwpx import read

        reader = "html"
        stdin = read(c, rich=True).encode("utf-8")
    elif c.info.fmt == "mobi":
        reader = "html"
        stdin = clean_html(books.text(c.info, c.settings)).encode("utf-8")
    elif c.info.details.get("encoding") and c.info.fmt != "rtf":
        text = read_string(c.info, c.settings)
        if reader == "html":
            text = clean_html(text)
        if reader == "markdown":
            reader = "markdown-raw_html-raw_tex-raw_attribute"
        stdin = text.encode("utf-8")
    else:
        sources = [c.src]
        if zipfile.is_zipfile(c.src):
            with zipfile.ZipFile(c.src) as z:
                check_zip(z, package=True)
    args = [
        c.tool("pandoc"),
        "--sandbox",
        "--from",
        reader,
        "--to",
        writer,
        "--wrap=none",
        "--ipynb-output=none",
        "--eol=lf",
        "--data-dir",
        str(c.work),
    ]
    if destination:
        args += ["-o", destination]
        if writer == "pptx" and c.settings.get("slide_level"):
            args.append(f"--slide-level={c.settings['slide_level']}")
        if writer in ("latex", "docbook", "tei", "jats", "fb2", "rtf", "icml", "opml", "texinfo"):
            args += ["--standalone"]
        if c.settings.get("title"):
            args += ["--metadata", "title=" + c.settings["title"]]
    result = run([*args, *sources], cwd=c.work, timeout=600, max_bytes=MAX_TEXT, stdin=stdin)
    return result.decode("utf-8", "strict")


def extract_text(c) -> str:
    info = c.info
    if info.kind == "text":
        text = read_string(info, c.settings)
    elif info.fmt == "hwpx":
        from .hwpx import read

        text = read(c)
    elif info.fmt in books.INPUTS:
        text = books.plain(c)
    elif info.kind == "mail":
        text = read_mail(info)
    elif info.kind == "fixed":
        from .xps import text as xps_text

        text = xps_text(c)
    elif info.kind == "pdf":
        from .pdf import text_pages

        indices = page_indices(c.settings.get("pages", ""), info.details["pages"])
        pages = []
        size = 0
        for content in text_pages(info, indices):
            size += len(content)
            if size > MAX_TEXT:
                raise Problem("Too much text. Select a smaller page range.", "limit")
            if not content.strip():
                c.warn("One or more pages have no text layer. Use OCR to read scanned content.")
            pages.append(content)
        text = "\n\n".join(pages)
    elif info.kind in ("subtitle", "transcript"):
        from .captions import read_cues

        text = "\n".join(cue["text"] for cue in read_cues(info, c.settings))
    else:
        text = pandoc(c, "plain")
    if not text.strip():
        raise Problem("No readable text. For a scanned PDF or image, select OCR.", "empty")
    return text


def write_text(c: Context, text: str):
    """Exports used by recognition, transcript editing, subtitle and document routes."""
    if not text.strip():
        raise Problem("No text was found to export.", "empty")
    title = c.settings.get("title", "")
    if c.target == "txt":
        try:
            c.output.write_text(
                text,
                encoding=c.settings.get("encoding", "utf-8"),
                newline="\r\n" if c.settings.get("newline") == "crlf" else "\n",
            )
        except UnicodeEncodeError as exc:
            raise Problem(
                "The selected character set cannot represent this text. Try UTF-8.", "encoding", str(exc)
            ) from exc
    elif c.target == "md":
        safe = re.sub(r"([\\\x60*_\[\]<>#~|])", r"\\\1", text)
        c.output.write_text(safe.replace("\n", "  \n"), encoding="utf-8", newline="\n")
    elif c.target == "docx":
        from docx import Document
        from docx.oxml import OxmlElement

        doc = Document()
        if title:
            doc.core_properties.title = title
            doc.add_heading(title, 0)
        for para in re.sub(r"[\0-\x08\x0b\x0c\x0e-\x1f]", "", text).split("\n\n"):
            p = doc.add_paragraph(para)
            if re.match(r"^\s*[\u0590-\u08ff]", para):
                p._p.get_or_add_pPr().append(OxmlElement("w:bidi"))
        doc.save(c.output)
    elif c.target == "pdf":
        render_pdf(c.output, plain_html(text), c.settings)
    elif c.target == "html":
        write_html(c, plain_html(text))
    else:
        pandoc(c, WRITERS[c.target], c.output, text)


def write_html(c, markup):
    title = html.escape(c.settings.get("title", ""))
    c.output.write_text(
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'">'
        f"<title>{title}</title></head><body>{markup}</body></html>",
        encoding="utf-8",
    )


def stream_transcode(c):
    # Incremental strict decoding prevents silent replacement and scales to very large logs.
    src = c.settings.get("input_encoding") or c.info.details.get("encoding") or "utf-8-sig"
    newline = "\r\n" if c.settings.get("newline") == "crlf" else "\n"
    try:
        with (
            c.src.open("r", encoding=src) as source,
            c.output.open("w", encoding=c.settings["encoding"], newline=newline) as dst,
        ):
            while chunk := source.read(256 * 1024):
                dst.write(chunk)
                c.report(source.buffer.tell() / c.info.size, "Converting text")
    except UnicodeError as exc:
        raise Problem(
            "Text cannot be decoded or represented in the selected encoding. Check Text settings.",
            "encoding",
            str(exc),
        ) from exc


def office_intermediate(c, target):
    from ..detect import detect

    intermediate = c.work / ("intermediate." + target)
    step = replace(
        c,
        route=Route("office", target, "Native layout", "Office"),
        output=intermediate,
        report=phase(c.report, 0, 0.55),
    )
    office(step)
    info = detect(intermediate, c.tools)
    if info.fmt != target or info.details.get("macros"):
        raise Problem("LibreOffice returned an unexpected intermediate file.", "verification")
    c.metrics["via"] = f"LibreOffice {target.upper()}"
    c.warn(
        f"Converted through {target.upper()} with LibreOffice. Fonts, links and fields may have changed."
    )
    return replace(c, files=[info], report=phase(c.report, 0.55, 1))


def office(c):
    """Use a disposable, hardened profile and only a private copy of the input."""
    from ..detect import detect
    from .officecheck import check_copy

    if not can_open_office(c.info):
        raise Problem("Native Office export is unavailable for this source.", "unsafe")
    source = c.work / f"source.{c.info.fmt}"
    shutil.copyfile(c.src, source)
    copied = detect(source, c.tools)
    if copied.fmt != c.info.fmt or copied.size != c.info.size:
        raise Problem("The Office source changed. Import the file again.", "changed")
    check_copy(source, copied)
    profile = c.work / "profile"
    user = profile / "user"
    user.mkdir(parents=True)
    group = "Common/Security/Scripting"
    values = [
        (group, "MacroSecurityLevel", "3"),
        (group, "DisableMacrosExecution", "true"),
        (group, "BlockUntrustedRefererLinks", "true"),
        ("Writer/Content/Update", "Link", "2"),
        ("Calc/Content/Update", "Link", "2"),
        ("Common/Misc", "FirstRun", "false"),
        ("Common/Load", "LoadPrinter", "false"),
        # A fresh profile would otherwise run Calc's GPU test and write a
        # lock beside cl-test.ods inside the portable installation.
        ("Common/Misc", "UseOpenCL", "false"),
    ]
    xml = "".join(
        f'<item oor:path="/org.openoffice.Office.{path}"><prop oor:name="{name}" oor:op="fuse">'
        f"<value>{value}</value></prop></item>"
        for path, name, value in values
    )
    (user / "registrymodifications.xcu").write_text(
        '<oor:items xmlns:oor="http://openoffice.org/2001/registry">' + xml + "</oor:items>",
        encoding="utf-8",
    )
    c.report(0.15, "Opening a private LibreOffice profile")
    extensions = c.work / "empty-extensions"
    extensions.mkdir()
    console = Path(c.tool("soffice")).with_suffix(".com")
    executable = console if os.name == "nt" and console.is_file() else c.tool("soffice")
    env = office_environment(executable)
    log = run(
        [
            executable,
            "-env:UserInstallation=" + profile.as_uri(),
            "-env:BUNDLED_EXTENSIONS=" + extensions.as_uri(),
            "--headless",
            "--nologo",
            "--norestore",
            "--nodefault",
            "--nofirststartwizard",
            "--convert-to",
            c.target,
            "--outdir",
            c.work,
            source,
        ],
        cwd=c.work,
        timeout=900,
        env=env,
    )
    result = c.work / f"source.{c.target}"
    if not result.is_file():
        raise Problem(
            "LibreOffice did not export this document. Check the file and temporary path or try reflow.",
            "feature",
            log.decode("utf-8", "replace")[-1800:],
        )
    result.rename(c.output)


def office_environment(executable):
    """Provide a local MSVC fallback only to our private Office child processes."""
    from ..resources import ROOT

    env = env_for_child()
    private = ROOT / "tools/LibreOffice/program"
    runtime = ROOT / "runtime/Lib/site-packages/shiboken6"
    if (
        os.name == "nt"
        and Path(executable).resolve().parent == private
        and ";" not in str(runtime)
        and runtime.resolve() == runtime
        and (runtime / "msvcp140.dll").is_file()
    ):
        env["PATH"] = os.pathsep.join([str(runtime), env.get("PATH", "")])
    return env


def execute(c: Context):
    if c.route.engine == "office":
        return office(c)
    if c.route.engine == "office-pages":
        from . import pdf

        page_source = office_intermediate(c, "pdf")
        return pdf.execute(replace(page_source, route=replace(c.route, engine="pdf-pages")))
    if c.info.kind == "text" and c.target == "txt":
        return stream_transcode(c)
    structured = (
        c.info.fmt in READERS
        or bool(bridge_target(c.info))
        or (c.info.fmt in {"mobi", "hwpx"} and c.tools.get("pandoc") and "html" in c.tools["readers"])
    )
    c.report(0.08, "Reading document")
    if c.target == "txt":
        return write_text(c, extract_text(c))
    if c.target in {"pdf", "html"} or c.route.engine == "doc-images":
        if c.info.fmt == "hwpx":
            from .hwpx import read

            markup = read(c, rich=True)
        else:
            markup = clean_html(pandoc(c, "html5")) if structured else plain_html(extract_text(c))
        if not markup.strip():
            raise Problem("No printable content found.", "empty")
        c.report(0.45, "Laying out text")
        if c.target == "html":
            write_html(c, markup)
        elif c.target == "pdf":
            render_pdf(c.output, markup, c.settings)
        else:
            from ..detect import detect
            from .pdf import rendered

            file = c.work / "render.pdf"
            render_pdf(file, markup, c.settings)
            info = detect(file, c.tools)
            total = info.details["pages"]
            with zipfile.ZipFile(c.output, "w") as z:
                for i, page in enumerate(rendered(info, range(total), c.settings["dpi"])):
                    buf = io.BytesIO()
                    page.save(buf, "PNG")
                    z.writestr(f"page-{i + 1:05d}.png", buf.getvalue())
                    c.report(0.5 + 0.5 * (i + 1) / total, f"Rendering page {i + 1}")
    elif structured:
        pandoc(c, WRITERS[c.target], c.output)
    else:
        write_text(c, extract_text(c))
