import re
from typing import List, Dict, Any, Iterator, Optional

# Where a long paragraph may be cut, best first: sentence end, line end, Chinese/Japanese stop, space.
BREAKS = [re.compile(p) for p in (r"(?<=[.!?])\s+", r"\n", r"[。！？；]", r"\s+")]


class DocumentChunker:
    def __init__(self, chunk_size: int = 800, chunk_overlap: int = 150):
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap

    def chunk_pages(
        self,
        pages_data: List[Dict[str, Any]],
        document_id: str,
        document_title: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Splits extracted pages/sections into bounded semantic chunks with overlap.
        Preserves exact page_number, section_title, chunk_index, and parent metadata.
        """
        chunks = []

        for item in pages_data:
            page_num = item.get("page_number")
            section_title = item.get("section_title")
            raw_text = item.get("text", "").strip()
            item_meta = item.get("metadata", {})

            if not raw_text:
                continue

            # Split by double newline into paragraphs
            paragraphs = [p.strip() for p in raw_text.split("\n\n") if p.strip()]
            current_chunk_text = ""
            # Every section with text in the current chunk, so its label is never wrong.
            sections = [section_title] if section_title else []

            def emit():
                chunks.append(self._create_chunk(
                    document_id=document_id,
                    chunk_index=len(chunks),
                    page_number=page_num,
                    section_title=" / ".join(dict.fromkeys(sections))[:255] or None,
                    text_content=current_chunk_text,
                    extra_meta=item_meta,
                ))

            for i, para in enumerate(paragraphs):
                # A heading is a short line without end punctuation that is followed by body text.
                is_heading = (
                    not section_title
                    and self._looks_like_heading(para)
                    and i + 1 < len(paragraphs)
                    and not self._looks_like_heading(paragraphs[i + 1])
                )
                # Keep a heading in the same chunk as the text below it.
                following = min(len(paragraphs[i + 1]), self.chunk_size // 2) if is_heading else 0
                separator = "\n\n"
                for piece in self._split_long(para):
                    if current_chunk_text and len(current_chunk_text) + len(piece) + following + 2 > self.chunk_size:
                        emit()
                        # Repeat the end of the last chunk for context, except when a new section starts.
                        if is_heading or not 0 < self.chunk_overlap < len(current_chunk_text):
                            current_chunk_text = ""
                        else:
                            current_chunk_text = current_chunk_text[-self.chunk_overlap:]
                        sections = [] if is_heading else sections[-1:]
                    if is_heading:
                        sections.append(para)
                    current_chunk_text = f"{current_chunk_text}{separator}{piece}".strip()
                    separator = " "

            if current_chunk_text:
                emit()

        return chunks

    @staticmethod
    def _looks_like_heading(para: str) -> bool:
        return len(para) < 70 and not para.endswith((".", ":", ";", ",", "?", "!"))

    def _split_long(self, para: str) -> Iterator[str]:
        """Cuts a paragraph above chunk_size into pieces, at the most natural break in reach."""
        if len(para) <= self.chunk_size:
            yield para
            return
        limit = self.chunk_size - self.chunk_overlap - 2  # room for the repeated text and a separator
        start = 0
        while len(para) - start > limit:
            window = para[start:start + limit]
            cut = limit
            for pattern in BREAKS:
                ends = [m.end() for m in pattern.finditer(window)]
                if ends and ends[-1] > limit // 2:
                    cut = ends[-1]
                    break
            yield window[:cut].strip()
            start += cut
        yield para[start:].strip()

    def _create_chunk(
        self,
        document_id: str,
        chunk_index: int,
        page_number: Optional[int],
        section_title: Optional[str],
        text_content: str,
        extra_meta: Dict[str, Any],
    ) -> Dict[str, Any]:
        return {
            "document_id": document_id,
            "chunk_index": chunk_index,
            "page_number": page_number,
            "section_title": section_title,
            "text_content": text_content,
            "chunk_metadata": {
                **extra_meta,
                "page": page_number,
                "section": section_title,
                "char_count": len(text_content),
                "token_estimate": max(1, len(text_content) // 4),
            }
        }
