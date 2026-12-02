const maxSourceBytes = 20 * 1024 * 1024;
const maxAvatarBytes = 256 * 1024;
const avatarSizes = [512, 384, 256, 192];
const invalidImageMessage = '无法读取图片，请换一张图片重试。';

export const avatarFileAccept = 'image/png,image/jpeg,image/webp,.png,.jpg,.jpeg,.webp';

function isSupportedAvatar(bytes: Uint8Array): boolean {
  const isPng = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]
    .every((byte, index) => bytes[index] === byte);
  const isJpeg = bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff;
  const isWebp = String.fromCharCode(...bytes.slice(0, 4)) === 'RIFF'
    && String.fromCharCode(...bytes.slice(8, 12)) === 'WEBP';
  return isPng || isJpeg || isWebp;
}

function encodeCanvas(canvas: HTMLCanvasElement): Promise<Blob> {
  return new Promise((resolve, reject) => {
    canvas.toBlob((blob) => {
      if (blob) resolve(blob);
      else reject(new Error(invalidImageMessage));
    }, 'image/webp', 0.86);
  });
}

function readAsDataUrl(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === 'string') resolve(reader.result);
      else reject(new Error(invalidImageMessage));
    };
    reader.onerror = () => reject(new Error(invalidImageMessage));
    reader.readAsDataURL(blob);
  });
}

export async function readAvatarImage(file: File): Promise<string> {
  if (file.size > maxSourceBytes) throw new Error('请选择 20 MB 以内的图片。');
  const signature = new Uint8Array(await file.slice(0, 12).arrayBuffer());
  if (!isSupportedAvatar(signature)) throw new Error('请选择 PNG、JPG 或 WebP 格式的图片。');

  const sourceUrl = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = sourceUrl;
    try {
      await image.decode();
    } catch {
      throw new Error(invalidImageMessage);
    }

    const canvas = document.createElement('canvas');
    const context = canvas.getContext('2d');
    if (!context || !image.naturalWidth || !image.naturalHeight) throw new Error(invalidImageMessage);

    const longestSide = Math.max(image.naturalWidth, image.naturalHeight);
    for (const limit of avatarSizes) {
      const scale = Math.min(1, limit / longestSide);
      canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      const blob = await encodeCanvas(canvas);
      if (blob.size <= maxAvatarBytes) return await readAsDataUrl(blob);
    }
    throw new Error('图片处理后仍超过头像大小限制，请换一张图片。');
  } finally {
    URL.revokeObjectURL(sourceUrl);
  }
}
