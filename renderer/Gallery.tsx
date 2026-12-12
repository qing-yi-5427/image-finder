import {
  memo,
  useMemo,
  useState,
  useLayoutEffect,
  useEffect,
  useRef,
} from "react";
import type { FileItem } from "../src/contracts.js";
import {
  firstImageAt,
  imagesInViewport,
  layoutImages,
  titleOf,
  type Box,
  type GalleryLayout,
  type Layout,
} from "./model";
import { Art } from "./Art";
import { Button, Icon } from "./ui";
import {
  clampThumbnail,
  thumbnailWheel,
  THUMB_STEP,
} from "../src/gallery-interaction";
type GalleryProps = {
  items: FileItem[];
  total: number;
  selected: string[];
  onSelect: (item: FileItem, e: React.MouseEvent) => void;
  onContextMenu: (item: FileItem, e: React.MouseEvent) => void;
  onFileDrag: (item: FileItem) => void;
  onOpen: (id: string, quick?: boolean) => void;
  onFavorite: (item: FileItem) => void;
  layout: Layout;
  target: number;
  onTargetChange: (value: number) => void;
  wheelEnabled: boolean;
  density: string;
  onLoadMore: () => void;
  loading: boolean;
  scrollRef: React.RefObject<HTMLDivElement | null>;
  onViewport: (index: number) => void;
};
export function Gallery({
  items,
  total,
  selected,
  onSelect,
  onContextMenu,
  onFileDrag,
  onOpen,
  onFavorite,
  layout,
  target,
  onTargetChange,
  wheelEnabled,
  density,
  onLoadMore,
  loading,
  scrollRef,
  onViewport,
}: GalleryProps) {
  const content = useRef<HTMLDivElement>(null);
  // App recreates these callbacks when selection or detail changes. Keep card
  // props stable while events always use the latest committed selection.
  const handlers = { onSelect, onContextMenu, onFileDrag, onOpen, onFavorite };
  const cardHandlers = useRef(handlers);
  useLayoutEffect(() => {
    cardHandlers.current = handlers;
  });
  const [viewport, setViewport] = useState({ width: 800, height: 600, top: 0 });
  useLayoutEffect(() => {
    const el = scrollRef.current,
      inner = content.current;
    if (!el || !inner) return;
    const update = () => {
      const style = getComputedStyle(inner);
      const next = {
        width:
          inner.clientWidth -
          parseFloat(style.paddingLeft) -
          parseFloat(style.paddingRight),
        height: el.clientHeight,
        top: el.scrollTop,
      };
      setViewport((value) =>
        value.width === next.width &&
        value.height === next.height &&
        value.top === next.top
          ? value
          : next,
      );
    };
    const scroll = () => {
      const top = el.scrollTop;
      setViewport((value) => (value.top === top ? value : { ...value, top }));
    };
    const observer = new ResizeObserver(update);
    observer.observe(el);
    observer.observe(inner);
    el.addEventListener("scroll", scroll, { passive: true });
    update();
    return () => {
      observer.disconnect();
      el.removeEventListener("scroll", scroll);
    };
  }, [scrollRef]);
  const caption = density === "comfortable" ? 55 : 30;
  const previousLayout = useRef<GalleryLayout | undefined>(undefined);
  const geometry = useMemo(
    () =>
      layoutImages(
        items,
        viewport.width,
        target,
        layout,
        caption,
        previousLayout.current,
      ),
    [items, viewport.width, target, layout, caption],
  );
  useLayoutEffect(() => {
    previousLayout.current = geometry;
  }, [geometry]);
  const selectedIds = useMemo(() => new Set(selected), [selected]);
  const hasStacks = useMemo(
    () => items.some((item) => item.localCount),
    [items],
  );
  const reflowAnchor = useRef<{
    id: string;
    index: number;
    fraction: number;
    viewportY: number;
  } | null>(null);
  const lastGeometry = useRef<{
    key: string;
    geometry: typeof geometry;
  } | null>(null);
  useLayoutEffect(() => {
    const key = `${layout}:${target}:${viewport.width}:${caption}`;
    const previous = lastGeometry.current,
      el = scrollRef.current;
    if (previous && previous.key !== key && el && content.current) {
      const padding =
        parseFloat(getComputedStyle(content.current).paddingTop) || 0;
      const oldIndex = firstImageAt(previous.geometry, el.scrollTop - padding);
      const old = previous.geometry.boxes[oldIndex];
      const anchor =
        reflowAnchor.current ??
        (old
          ? {
              id: old.item.id,
              index: oldIndex,
              fraction:
                (el.scrollTop - padding - old.y) /
                (old.height + previous.geometry.caption),
              viewportY: 0,
            }
          : null);
      const indexed = anchor && geometry.boxes[anchor.index];
      const next =
        anchor &&
        (indexed?.item.id === anchor.id
          ? indexed
          : geometry.boxes.find((b) => b.item.id === anchor.id));
      if (next && anchor) {
        el.scrollTop =
          padding +
          next.y +
          anchor.fraction * (next.height + caption) -
          anchor.viewportY;
        setViewport((value) => ({ ...value, top: el.scrollTop }));
      }
      reflowAnchor.current = null;
    }
    lastGeometry.current = { key, geometry };
  }, [geometry, layout, target, viewport.width, caption, scrollRef]);
  const wheelState = useRef({
    geometry,
    target,
    caption,
    wheelEnabled,
    onTargetChange,
  });
  wheelState.current = {
    geometry,
    target,
    caption,
    wheelEnabled,
    onTargetChange,
  };
  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    let remainder = 0,
      pending = 0,
      lastTime = 0,
      frame = 0;
    const wheel = (event: WheelEvent) => {
      const state = wheelState.current;
      if (
        !event.ctrlKey ||
        !state.wheelEnabled ||
        !event.deltaY ||
        (event.target as Element)?.closest(
          'input,textarea,select,[contenteditable],.if-popover,[role="dialog"]',
        ) ||
        document.querySelector(".if-modal-overlay")
      )
        return;
      // React's delegated wheel listener is passive; this scoped native listener
      // cancels Chromium page zoom without changing normal or preview scrolling.
      event.preventDefault();
      if (event.timeStamp - lastTime > 250) remainder = 0;
      lastTime = event.timeStamp;
      const delta = thumbnailWheel(
        remainder,
        event.deltaY,
        event.deltaMode,
        el.clientHeight,
      );
      remainder = delta.remainder;
      if (!delta.steps) return;
      pending -= delta.steps * THUMB_STEP;
      if (frame) return;
      const bounds = el.getBoundingClientRect(),
        inner = content.current;
      if (inner) {
        const rect = inner.getBoundingClientRect(),
          style = getComputedStyle(inner);
        const x = event.clientX - rect.left - parseFloat(style.paddingLeft);
        const y = event.clientY - rect.top - parseFloat(style.paddingTop);
        const candidates = imagesInViewport(state.geometry, y, y);
        const under =
          candidates.find((b) => x >= b.x && x <= b.x + b.width) ??
          candidates[0];
        if (under)
          reflowAnchor.current = {
            id: under.item.id,
            index: state.geometry.boxes.indexOf(
              under,
              firstImageAt(state.geometry, y),
            ),
            fraction: (y - under.y) / (under.height + state.caption),
            viewportY: event.clientY - bounds.top,
          };
      }
      frame = requestAnimationFrame(() => {
        frame = 0;
        const next = clampThumbnail(wheelState.current.target + pending);
        pending = 0;
        if (next === wheelState.current.target) reflowAnchor.current = null;
        else {
          wheelState.current.target = next;
          wheelState.current.onTargetChange(next);
        }
      });
    };
    el.addEventListener("wheel", wheel, { passive: false });
    return () => {
      el.removeEventListener("wheel", wheel);
      if (frame) cancelAnimationFrame(frame);
    };
  }, [scrollRef]);
  useEffect(() => {
    if (
      items.length < total &&
      !loading &&
      (scrollRef.current?.scrollTop ?? viewport.top) + viewport.height >
        geometry.height - 900
    )
      onLoadMore();
  }, [
    viewport.top,
    viewport.height,
    geometry.height,
    scrollRef,
    items.length,
    total,
    loading,
    onLoadMore,
  ]);
  const visible = imagesInViewport(
    geometry,
    viewport.top - 500,
    viewport.top + viewport.height + 500,
  );
  const firstVisible = firstImageAt(geometry, viewport.top);
  useEffect(
    () => onViewport(firstVisible === items.length ? 0 : firstVisible),
    [firstVisible, onViewport, items.length],
  );
  return (
    <div
      className="if-gallery-scroll"
      ref={scrollRef}
      data-testid="gallery-scroll"
      data-thumbnail-size={target}
      data-layout={layout}
    >
      <div className="if-gallery" ref={content}>
        <div
          className="if-virtual-canvas"
          style={{ height: geometry.height }}
          data-total={total}
          data-loaded={items.length}
          data-rendered={visible.length}
        >
          {visible.map((b) => (
            <GalleryCard
              key={b.item.id}
              b={b}
              caption={caption}
              density={density}
              selected={selectedIds.has(b.item.id)}
              handlers={cardHandlers}
            />
          ))}
        </div>
      </div>
      <div className="if-gallery-end">
        {loading ? (
          "正在读取…"
        ) : items.length < total ? (
          <Button variant="ghost" onClick={() => onLoadMore()}>
            继续加载 ({items.length} / {total})
          </Button>
        ) : (
          <>
            <Icon name="check" size={12} />
            已加载 {total} {hasStacks ? "项" : "张"}
          </>
        )}
      </div>
    </div>
  );
}

const GalleryCard = memo(function GalleryCard({
  b,
  caption,
  density,
  selected,
  handlers,
}: {
  density: string;
  handlers: React.RefObject<Pick<GalleryProps,
    "onSelect" | "onContextMenu" | "onFileDrag" | "onOpen" | "onFavorite"
  >>;
  b: Box;
  caption: number;
  selected: boolean;
}) {
  return (
    <div
      className={`if-gallery-card ${selected ? "selected" : ""}`}
      style={{
        position: "absolute",
        top: b.y,
        left: b.x,
        width: b.width,
        height: b.height + caption,
      }}
      data-file-id={b.item.id}
      onContextMenu={(e) => {
        e.preventDefault();
        handlers.current.onContextMenu(b.item, e);
      }}
    >
      <button
        className="if-card-image-button"
        style={{ height: b.height, width: "100%" }}
        aria-label={`选择 ${titleOf(b.item)}`}
        aria-pressed={selected}
        draggable
        onDragStart={(event) => {
          event.preventDefault();
          handlers.current.onFileDrag(b.item);
        }}
        onClick={(e) => handlers.current.onSelect(b.item, e)}
        onDoubleClick={() => handlers.current.onOpen(b.item.id)}
      >
        {/* The virtual gallery already bounds the set of mounted images.
            Leave missing thumbnails lazy so scrolling won't force generation. */}
        <Art
          item={b.item}
          loading={b.item.thumbnailKey ? "eager" : "lazy"}
          style={{ width: "100%", height: "100%" }}
        />
        {(b.item.localCount ?? 1) > 1 && (
          <span className="if-stack-badge">
            <Icon name="layers" size={11} />
            {b.item.matchedCount} 匹配 / 本地 {b.item.localCount} 张
          </span>
        )}
      </button>
      <div className="if-card-meta">
        <span title={titleOf(b.item)}>{titleOf(b.item)}</span>
        <button
          className={`if-card-favorite ${b.item.favorite ? "active" : ""}`}
          onClick={() => handlers.current.onFavorite(b.item)}
          aria-label={b.item.favorite ? "取消收藏" : "收藏图片"}
        >
          <Icon name="heart" size={12} />
        </button>
      </div>
      {density === "comfortable" && (
        <div className="if-card-secondary">
          {b.item.creatorName || "作者待补全"} ·{" "}
          {b.item.width && b.item.height
            ? `${b.item.width} × ${b.item.height}`
            : "尺寸待读取"}
        </div>
      )}
    </div>
  );
});
