"""In-memory fixtures, no Office installation or private samples."""
import io
import os
from pathlib import Path
import sys
import unittest
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
import zstandard

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'Backend'))
import source_plugins as sources


class Documents(unittest.TestCase):
    def test_pdf(self):
        writer = PdfWriter()
        page = writer.add_blank_page(width=400, height=300)
        font = DictionaryObject({NameObject('/'+k): NameObject('/'+v) for k,v in
                                 dict(Type='Font',Subtype='Type1',BaseFont='Helvetica').items()})
        page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'):
            DictionaryObject({NameObject('/F1'): font})})
        content = DecodedStreamObject()
        content.set_data(b'BT /F1 14 Tf 20 160 Td (Memory test) Tj ET')
        page[NameObject('/Contents')] = content
        data = io.BytesIO()
        writer.write(data)
        raw = data.getvalue()
        self.assertIn("Memory test", sources._windows_document_text(raw, ".pdf"))
        if os.name == "nt":
            result = sources.parse_export(Path("sample.pdf"), raw, "documents")
            self.assertIn("Memory test", result.records[0].text)

    def test_rtf(self):
        raw = br"{\rtf1\ansi\uc1\u35760?\u24518?}"
        self.assertIn("记忆", sources._windows_document_text(raw, ".rtf"))

    @unittest.skipUnless(os.name == "nt", "Windows decoder")
    def test_zstd(self):
        raw = "隔离样本".encode()
        self.assertEqual(sources._decompress_zstd_bytes(zstandard.ZstdCompressor().compress(raw)), raw)


if __name__ == "__main__":
    unittest.main()
