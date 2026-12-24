import { deflateSync } from 'node:zlib';
import { describe, expect, it } from 'vitest';
import { decodePng, toAnsi } from './terminal3d.mjs';

function png(width, height, scanlines) {
  const chunk = (type, data) => {
    const head = Buffer.alloc(8);
    head.writeUInt32BE(data.length, 0);
    head.write(type, 4, 'latin1');
    return Buffer.concat([head, data, Buffer.alloc(4)]); // the decoder does not check CRCs
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(width, 0);
  ihdr.writeUInt32BE(height, 4);
  ihdr.set([8, 2], 8);
  return Buffer.concat([Buffer.alloc(8), chunk('IHDR', ihdr), chunk('IDAT', deflateSync(Buffer.from(scanlines))), chunk('IEND', Buffer.alloc(0))]);
}

describe('terminal3d', () => {
  it('undoes every PNG scanline filter', () => {
    const image = decodePng(png(2, 5, [
      0, 10, 20, 30, 40, 50, 60,
      1, 10, 20, 30, 30, 30, 30, // left
      2, 0, 0, 0, 0, 0, 0, // up
      3, 5, 10, 15, 15, 15, 15, // average
      4, 0, 0, 0, 0, 0, 0, // paeth
    ]));
    const row = [10, 20, 30, 40, 50, 60];
    expect([...image.data]).toEqual([...row, ...row, ...row, ...row, ...row]);
  });

  it('puts the upper pixel in the foreground and the lower in the background', () => {
    const image = { width: 2, height: 2, bpp: 3, data: Buffer.from([1, 2, 3, 1, 2, 3, 4, 5, 6, 4, 5, 6]) };
    expect(toAnsi(image)).toEqual(['\x1b[38;2;1;2;3;48;2;4;5;6m▀▀\x1b[0m']);
  });
});
