// Payload types for GET /api/cases/{c}/items/{id}/render (analyser/features/viewer.py). Everything is DERIVED.
export interface RenderBase {
  kind: 'sheet' | 'document' | 'slides' | 'pdf' | 'email' | 'html' | 'text' | 'image' | 'media' | 'listing' | 'sqlite' | 'none' | 'unavailable';
  item_id: number; name: string; ext: string | null; mime: string | null; sha256: string | null; size: number | null;
  derived: true; notice: string;
}

export interface SheetInfo { name: string; index: number; state: string; rows: number; cols: number; dims: string }
/** [col, display, type, styleIdx, raw?, formula?] */
export type SheetCell = [number, string, 'n' | 's' | 'd' | 'b' | 'e' | 'z' | 'f', number, (string | number | boolean | null)?, string?];
export interface SheetRow { r: number; h?: number; hidden?: boolean; c: SheetCell[] }
export interface CellStyle { b?: 1; i?: 1; u?: 1; x?: 1; fc?: string; bg?: string; sz?: number; ha?: string; va?: string; w?: 1; bd?: string }
export interface SheetPayload extends RenderBase {
  kind: 'sheet'; format: string; sheets: SheetInfo[]; sheet: number; sheet_name: string; offset: number; limit: number;
  notes: string[]; rows: number; cols: number; col_widths: number[]; col_hidden: boolean[]; frozen: { rows: number; cols: number } | null;
  styles: CellStyle[]; merges: { r1: number; c1: number; r2: number; c2: number }[]; data: SheetRow[]; truncated_cols: number; gridlines: boolean;
}

export interface DocumentPayload extends RenderBase {
  kind: 'document'; format: string; fidelity: 'high' | 'structural' | 'medium' | 'approximate'; html: string; banner?: string;
  notices: string[]; headers: string[]; footers: string[]; comments: { id: string; author: string; date: string; text: string }[];
  revisions: { insertions: number; deletions: number; deleted_text: string[] } | null; blocked: string[]; removed: string[];
  meta?: Record<string, string | number>; fallback?: boolean; presentation?: boolean; error?: string;
}

export interface SlideRun { t: string; b?: 1; i?: 1; u?: 1; sz?: number; c?: string }
export interface SlidePara { level: number; align?: string; runs: SlideRun[]; bullet?: boolean; dsz?: number }
export interface SlideShape {
  type: 'text' | 'picture' | 'table' | 'chart' | 'shape'; x: number; y: number; w: number; h: number; rot?: number;
  fill?: string; line?: string; paras?: SlidePara[]; src?: string; rows?: string[][]; first_row?: boolean; label?: string;
  series?: string[]; role?: 'title' | 'subtitle' | 'body'; valign?: string;
}
export interface Slide { index: number; title: string; hidden: boolean; layout: string; shapes: SlideShape[]; notes: string; bg: string | null }
export interface SlidesPayload extends RenderBase { kind: 'slides'; format: string; width: number; height: number; slides: Slide[]; notices: string[]; default_sz: number }

export interface PdfPayload extends RenderBase { kind: 'pdf'; pages: number; sizes: [number, number][]; meta?: Record<string, string>; error?: string; detail?: string }
export interface PdfFind { q: string; hits: { page: number; rects: [number, number, number, number][]; snippet: string }[]; total: number; capped?: boolean }

export interface EmailAttachment { name: string; mime: string | null; size: number; cid: string | null; inline: boolean; shown_inline?: boolean; item_id?: number; category?: string }
export interface EmailPayload extends RenderBase {
  kind: 'email'; subject: string; headers: [string, string][]; html: string; body_type: 'html' | 'text'; has_text_alternative: boolean;
  text: string; attachments: EmailAttachment[]; blocked: string[]; blocked_count: number; removed: string[]; links: number;
}
export interface HtmlPayload extends RenderBase { kind: 'html'; html: string; blocked: string[]; blocked_count: number; removed: string[]; links: number; truncated: boolean }

export interface TextPayload extends RenderBase {
  kind: 'text'; encoding: string; syntax: string | null; total_lines: number; offset: number; limit: number; lines: string[];
  truncated_lines: boolean; pretty_available: boolean; pretty: boolean; pretty_error: string | null; chars: number; truncated?: boolean;
}
export type LinesPayload = Omit<TextPayload, keyof RenderBase | 'kind'>;

export interface ImagePayload extends RenderBase { kind: 'image'; browser_native: boolean; frames: number; width: number | null; height: number | null; decode_error?: string; image_format?: string }
export interface MediaPayload extends RenderBase { kind: 'media'; media: 'audio' | 'video'; playable: boolean; meta: Record<string, string | number> }
export interface ListingChild { id: number; name: string; ext: string | null; size: number | null; mtime: number | null; category: string | null; is_dir: boolean; is_container: boolean; status: string; children: number }
export interface ListingPayload extends RenderBase { kind: 'listing'; container: string; total: number; offset: number; limit: number; children: ListingChild[]; status: string; status_detail: string | null }
export interface SqliteTable { name: string; type: string; rows: number | null; sql: string }
export interface SqlitePayload extends RenderBase { kind: 'sqlite'; tables: SqliteTable[]; notes: string[] }
export interface SqliteRows { table: string; columns: string[]; types: string[]; rows: (string | number | null | { blob: number; hex: string })[][]; offset: number; limit: number }
export interface NonePayload extends RenderBase { kind: 'none' | 'unavailable'; message: string; reason?: string }

export type RenderPayload = SheetPayload | DocumentPayload | SlidesPayload | PdfPayload | EmailPayload | HtmlPayload | TextPayload
  | ImagePayload | MediaPayload | ListingPayload | SqlitePayload | NonePayload;
