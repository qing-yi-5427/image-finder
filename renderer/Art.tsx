import { useState, useEffect } from "react";
import type { FileItem } from "../src/contracts.js";
import { imageUrl, titleOf } from "./model";
import { Icon } from "./ui";

export type OriginalCheck = { bytes: number; mtimeMs: number; stamp?: string | null };

export function canReuseOriginal(item: FileItem) {
  return item.bytes >= 8 * 1024 * 1024 && item.bytes <= 64 * 1024 * 1024 &&
    /\.(jpe?g|png)$/i.test(item.relativePath);
}

// An active navigation starts the check alongside the detail query. Retry
// and changed metadata must obtain a fresh version, never an older URL.
function CheckedOriginal({
  item, src, failed, check,
}: {
  item: FileItem;
  src: string;
  failed: () => void;
  check?: OriginalCheck;
}) {
  const originals = window.imageFinder.originals!;
  const [fresh, setFresh] = useState<string>();
  useEffect(() => {
    if (check) return;
    let current = true;
    originals.version(item.id).then(
      value => { if (current) setFresh(value); },
      () => { if (current) failed(); },
    );
    return () => { current = false; };
  }, [item.id, originals, check]);
  const stamp = check ? check.stamp : fresh;
  return stamp ? (
    <img
      loading="eager"
      src={src + "&stamp=" + encodeURIComponent(stamp)}
      alt={titleOf(item)}
      draggable={false}
      onLoad={e => originals.remember(e.currentTarget, item.bytes)}
      onError={failed}
    />
  ) : null;
}

export function Art({
  item,
  original = false,
  originalCheck,
  loading = original ? "eager" : "lazy",
  style,
}: {
  item: FileItem;
  original?: boolean;
  originalCheck?: OriginalCheck;
  loading?: "eager" | "lazy";
  style?: React.CSSProperties;
}) {
  const [failed, setFailed] = useState(false),
    [retry, setRetry] = useState(0);
  useEffect(
    () => setFailed(false),
    [item.id, item.thumbnailKey, item.mtimeMs, item.bytes, original],
  );
  const src = `${imageUrl(item.id, original)}&v=${encodeURIComponent(`${item.mtimeMs}-${item.bytes}-${item.thumbnailKey ?? "pending"}-${retry}`)}`;
  const checked = original && window.imageFinder?.originals && canReuseOriginal(item);
  const check = checked && !retry && originalCheck?.bytes === item.bytes &&
    originalCheck.mtimeMs === item.mtimeMs ? originalCheck : undefined;
  return (
    <div
      className="if-art"
      style={{
        ...style,
        aspectRatio:
          item.width && item.height ? String(item.width / item.height) : "1",
      }}
    >
      {failed || check?.stamp === null ? (
        <div
          className="if-placeholder"
          title="点击重试预览"
          onClick={(e) => {
            e.stopPropagation();
            setRetry((n) => n + 1);
            setFailed(false);
          }}
        >
          <Icon name="image-off" size={25} />
          <span>{item.missing ? "文件缺失或目录离线" : "预览暂时不可用"}</span>
          <small>点击重试预览</small>
        </div>
      ) : checked ? (
        <CheckedOriginal key={src} item={item} src={src} check={check} failed={() => setFailed(true)} />
      ) : (
        <img
          loading={loading}
          src={src}
          alt={titleOf(item)}
          draggable={false}
          onError={() => setFailed(true)}
        />
      )}
    </div>
  );
}
