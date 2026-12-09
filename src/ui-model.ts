import { MAX_IPC_IDS, MAX_IPC_PAYLOAD_LENGTH } from "./contracts.js";
import type { FileItem, Filter, QueryRequest,TagGroup } from "./contracts.js";
export function updateTagGroup(groups:TagGroup[]|undefined,index:number,patch:Partial<TagGroup>):TagGroup[]{const result=Array.from({length:Math.max(4,groups?.length??0)},(_,i)=>groups?.[i]??{ids:[],mode:'any' as const});result[index]={...result[index],...patch};return result;}
export const titleOf = (item: FileItem) =>
  item.title || item.relativePath.split(/[\\/]/).at(-1) || item.id;
export const imageUrl = (id: string, original = false) =>
  `image-finder://image/${encodeURIComponent(id)}?variant=${original ? "original" : "thumbnail"}`;
export const bytes = (n: number) =>
  n >= 1024 ** 3
    ? `${(n / 1024 ** 3).toFixed(2)} GiB`
    : n >= 1024 ** 2
      ? `${(n / 1024 ** 2).toFixed(2)} MiB`
      : `${(n / 1024).toFixed(1)} KiB`;
export type Layout = "rows" | "masonry" | "grid";
export type Box = {
  item: FileItem;
  x: number;
  y: number;
  width: number;
  height: number;
};
export function cleanPayload(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(cleanPayload);
  if (value && typeof value === "object")
    return Object.fromEntries(
      Object.entries(value)
        .filter(
          ([key, v]) =>
            v !== undefined &&
            !(key === "text" && typeof v === "string" && !v.trim()),
        )
        .map(([key, v]) => [key, cleanPayload(v)]),
    );
  return value;
}
export interface GalleryLayout {
  boxes: Box[];
  height: number;
  maxImageHeight: number;
  width: number;
  target: number;
  mode: Layout;
  caption: number;
  columnHeights?: number[];
  unfinishedRow?: number;
}

/** Top edges are ordered, including masonry's shortest-column placement. */
export function firstImageAt(layout: GalleryLayout, top: number) {
  const { boxes, maxImageHeight, caption } = layout;
  let low = 0, high = boxes.length;
  while (low < high) {
    const mid = Math.floor((low + high) / 2);
    if (boxes[mid].y + maxImageHeight + caption < top) low = mid + 1;
    else high = mid;
  }
  while (low < boxes.length && boxes[low].y + boxes[low].height + caption < top) low++;
  return low;
}

export function imagesInViewport(layout: GalleryLayout, top: number, bottom: number) {
  const visible: Box[] = [];
  for (let i = firstImageAt(layout, top); i < layout.boxes.length; i++) {
    const box = layout.boxes[i];
    if (box.y > bottom) break;
    if (box.y + box.height + layout.caption >= top) visible.push(box);
  }
  return visible;
}

/** The bridge checks the JSON string length as well as the number of IDs. */
export function priorityFileBatches(fileIds: string[], priority: number) {
  const batches: string[][] = [];
  const envelope = JSON.stringify({ fileIds: [], priority }).length;
  let batch: string[] = [], length = envelope;
  for (const id of fileIds) {
    const encoded = JSON.stringify(id).length;
    if (batch.length === MAX_IPC_IDS || (batch.length && length + encoded + 1 > MAX_IPC_PAYLOAD_LENGTH)) {
      batches.push(batch);
      batch = [];
      length = envelope;
    }
    length += encoded + (batch.length ? 1 : 0);
    batch.push(id);
  }
  if (batch.length) batches.push(batch);
  return batches;
}

export function appendGalleryPage(old: FileItem[], page: FileItem[]) {
  if (!old.length) return page;
  const newIds = new Set(page.map(item => item.id));
  for (const item of old) newIds.delete(item.id);
  return newIds.size ? old.concat(page.filter(item => newIds.has(item.id))) : old;
}

/** Geometry has no DOM dependency; all layouts can cull the same viewport. */
export function layoutImages(
  items: FileItem[],
  width: number,
  target: number,
  layout: Layout,
  caption = 44,
  previous?: GalleryLayout,
): GalleryLayout {
  const gap = 9;
  width = Math.max(1, width);
  // A page append only changes the final, incomplete justified row. Verify the
  // prefix by identity so query changes and refreshed metadata always reflow.
  const prefix = previous && previous.width === width && previous.target === target &&
    previous.mode === layout && previous.caption === caption && previous.boxes.length < items.length &&
    previous.boxes.every((box, i) => box.item === items[i]) ? previous : undefined;
  const start = prefix?.unfinishedRow ?? prefix?.boxes.length ?? 0;
  const boxes = prefix ? prefix.boxes.slice(0, start) : [];
  const geometry = { boxes, width, target, mode: layout, caption };
  const ratio = (item: FileItem) =>
    Math.max(
      0.15,
      Math.min(6, item.width && item.height ? item.width / item.height : 1),
    );
  if (layout === "masonry") {
    const columns = Math.max(1, Math.floor(width / (target * 0.85)));
    const w = (width - gap * (columns - 1)) / columns;
    const heights = prefix?.columnHeights?.slice() ?? Array<number>(columns).fill(0);
    for (let i = start; i < items.length; i++) {
      const item = items[i];
      const col = heights.indexOf(Math.min(...heights));
      const h = w / ratio(item);
      boxes.push({
        item,
        x: col * (w + gap),
        y: heights[col],
        width: w,
        height: h,
      });
      heights[col] += h + caption + gap;
    }
    return { ...geometry, height: Math.max(0, ...heights), columnHeights: heights, maxImageHeight: w / 0.15 };
  }
  if (layout === "grid") {
    const columns = Math.max(1, Math.floor(width / (target * 0.8)));
    const w = (width - gap * (columns - 1)) / columns;
    for (let i = start; i < items.length; i++)
      boxes.push({
        item: items[i],
        x: (i % columns) * (w + gap),
        y: Math.floor(i / columns) * (w + caption + gap),
        width: w,
        height: w,
      });
    return {
      ...geometry, maxImageHeight: w,
      height: Math.ceil(items.length / columns) * (w + caption + gap),
    };
  }
  let row: FileItem[] = [];
  let sum = 0,
    y = prefix?.boxes[start]?.y ?? prefix?.height ?? 0;
  const flush = (last = false) => {
    const h = Math.max(
      1,
      Math.min(
        last ? target : target * 1.28,
        (width - gap * (row.length - 1)) / sum,
      ),
    );
    let x = 0;
    for (const item of row) {
      const w = ratio(item) * h;
      boxes.push({ item, x, y, width: w, height: h });
      x += w + gap;
    }
    y += h + caption + gap;
    row = [];
    sum = 0;
  };
  for (let i = start; i < items.length; i++) {
    const item = items[i];
    row.push(item);
    sum += ratio(item);
    if (sum * target + gap * (row.length - 1) >= width) flush();
  }
  const unfinishedRow = row.length ? items.length - row.length : undefined;
  if (row.length) flush(true);
  return { ...geometry, height: y, unfinishedRow, maxImageHeight: Math.max(1, target * 1.28) };
}
export function validateFilter(filter: Filter): string | null {
  for (const [min, max, label] of [
    ["widthMin", "widthMax", "宽度"],
    ["heightMin", "heightMax", "高度"],
    ["bytesMin", "bytesMax", "文件大小"],
  ] as const) {
    if (
      (filter[min] !== undefined &&
        (!Number.isFinite(filter[min]) || filter[min]! < 0)) ||
      (filter[max] !== undefined &&
        (!Number.isFinite(filter[max]) || filter[max]! < 0))
    )
      return `${label}必须是非负数`;
    if (
      filter[min] !== undefined &&
      filter[max] !== undefined &&
      filter[min]! > filter[max]!
    )
      return `${label}下限不能大于上限`;
  }
  if (
    filter.aspect !== undefined &&
    (!Number.isFinite(filter.aspect) || filter.aspect <= 0)
  )
    return "比例必须大于0";
  return null;
}
export function composeQuery(
  filter: Filter,
  text: string,
  scope: Filter,
  sort: QueryRequest["sort"],
  stack: boolean,
): QueryRequest {
  return {
    filter: {
      ...filter,
      ...scope,
      tags: [...(filter.tags ?? []), ...(scope.tags ?? [])],
      ...(text.trim() ? { text: text.trim() } : {}),
    },
    sort: sort === "color" && !filter.color ? "added_desc" : sort,
    stackArtworks: stack,
    limit: 120,
    offset: 0,
  };
}
