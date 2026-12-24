package com.triedtrueconsulting.securehome;

import java.io.DataInputStream;
import java.io.EOFException;
import java.io.IOException;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.util.ArrayList;
import java.util.List;

/**
 * Takes live video apart, picture by picture, as it arrives. The laptop sends MP4 in
 * pieces (usb-os/secure_home/live.py), with one H.264 or H.265 track.
 */
final class FragmentReader {
    /** One picture, in the form Android's decoder wants. */
    static final class Picture {
        final byte[] data;
        final long timeUs;
        final boolean key;

        Picture(byte[] data, long timeUs, boolean key) {
            this.data = data;
            this.timeUs = timeUs;
            this.key = key;
        }
    }

    interface Receiver {
        /** Return false to stop. */
        boolean picture(Picture picture) throws IOException;
    }

    // Anything larger is not from the laptop, and must not fill the phone's memory.
    private static final int MAX_BOX = 16 * 1024 * 1024;

    String mime;
    int width;
    int height;

    /** What the decoder needs before the first picture. H.264 has two parts, H.265 one. */
    final List<byte[]> setup = new ArrayList<>();

    private final DataInputStream in;
    private long timescale = 90000;
    private int lengthSize = 4;
    private int usualDuration;
    private int usualSize;
    private long time;
    private final List<int[]> samples = new ArrayList<>(); // size and duration

    FragmentReader(InputStream in) {
        this.in = new DataInputStream(in);
    }

    /** Read up to the start of the video, so that mime, width, height and setup are known. */
    void open() throws IOException {
        while (mime == null) {
            if (!next(null)) {
                throw new EOFException("No video");
            }
        }
    }

    /** Hand over every picture until the video ends or the receiver has enough. */
    void read(Receiver receiver) throws IOException {
        while (next(receiver)) {}
    }

    private boolean next(Receiver receiver) throws IOException {
        int first = in.read();
        if (first < 0) {
            return false;
        }
        long size =
                ((long) first << 24)
                        | in.readUnsignedByte() << 16
                        | in.readUnsignedByte() << 8
                        | in.readUnsignedByte();
        int type = in.readInt();
        long body = size == 1 ? in.readLong() - 16 : size - 8;
        if (body < 0 || body > MAX_BOX) {
            throw new IOException("Unreadable video");
        }
        byte[] bytes = new byte[(int) body];
        in.readFully(bytes);
        try {
            if (type == name("moov")) {
                readMovie(ByteBuffer.wrap(bytes));
                if (mime == null) {
                    throw new IOException("No video track");
                }
            } else if (type == name("moof")) {
                samples.clear();
                readFragment(ByteBuffer.wrap(bytes));
            } else if (type == name("mdat") && receiver != null) {
                return handOver(bytes, receiver);
            }
        } catch (RuntimeException error) { // a length inside points outside
            throw new IOException("Unreadable video", error);
        }
        return true;
    }

    private void readMovie(ByteBuffer box) {
        while (box.remaining() >= 8) {
            ByteBuffer child = child(box);
            int type = child.getInt(4);
            child.position(8);
            if (type == name("trak")
                    || type == name("mdia")
                    || type == name("minf")
                    || type == name("stbl")
                    || type == name("mvex")) {
                readMovie(child);
            } else if (type == name("mdhd")) {
                boolean large = child.get(8) == 1;
                timescale = child.getInt(large ? 28 : 20) & 0xffffffffL;
            } else if (type == name("trex")) {
                usualDuration = child.getInt(20);
                usualSize = child.getInt(24);
            } else if (type == name("stsd")) {
                child.position(16);
                readFormat(child(child));
            }
        }
    }

    private void readFormat(ByteBuffer entry) {
        int type = entry.getInt(4);
        boolean older = type == name("avc1") || type == name("avc3");
        if (!older && type != name("hvc1") && type != name("hev1")) {
            return;
        }
        width = entry.getShort(32) & 0xffff;
        height = entry.getShort(34) & 0xffff;
        entry.position(86);
        while (entry.remaining() >= 8) {
            ByteBuffer child = child(entry);
            int kind = child.getInt(4);
            child.position(8);
            if (older && kind == name("avcC")) {
                child.position(12);
                lengthSize = (child.get() & 3) + 1;
                setup.add(units(child, child.get() & 31));
                setup.add(units(child, child.get() & 255));
                mime = "video/avc";
            } else if (!older && kind == name("hvcC")) {
                child.position(29);
                lengthSize = (child.get() & 3) + 1;
                int groups = child.get() & 255;
                ByteBuffer all = ByteBuffer.allocate(child.capacity() * 2);
                for (int group = 0; group < groups; group++) {
                    child.get(); // kind of unit, which each unit also says itself
                    all.put(units(child, child.getShort() & 0xffff));
                }
                setup.add(taken(all));
                mime = "video/hevc";
            }
        }
    }

    /** Units with a two-byte length, joined with start codes in between. */
    private static byte[] units(ByteBuffer from, int count) {
        ByteBuffer all = ByteBuffer.allocate(from.remaining() * 2 + 4);
        for (int unit = 0; unit < count; unit++) {
            byte[] one = new byte[from.getShort() & 0xffff];
            from.get(one);
            all.putInt(1).put(one);
        }
        return taken(all);
    }

    private static byte[] taken(ByteBuffer from) {
        byte[] bytes = new byte[from.position()];
        from.flip();
        from.get(bytes);
        return bytes;
    }

    private void readFragment(ByteBuffer box) {
        int duration = usualDuration;
        int size = usualSize;
        while (box.remaining() >= 8) {
            ByteBuffer child = child(box);
            int type = child.getInt(4);
            child.position(8);
            if (type == name("traf")) {
                readFragment(child);
            } else if (type == name("tfhd")) {
                int flags = child.getInt() & 0xffffff;
                child.getInt(); // track
                skip(child, flags, 0x1, 8);
                skip(child, flags, 0x2, 4);
                if ((flags & 0x8) != 0) {
                    duration = child.getInt();
                }
                if ((flags & 0x10) != 0) {
                    size = child.getInt();
                }
            } else if (type == name("tfdt")) {
                boolean large = child.getInt() >>> 24 == 1;
                time = large ? child.getLong() : child.getInt() & 0xffffffffL;
            } else if (type == name("trun")) {
                int flags = child.getInt() & 0xffffff;
                int count = child.getInt();
                skip(child, flags, 0x1, 4);
                skip(child, flags, 0x4, 4);
                for (int sample = 0; sample < count; sample++) {
                    int lasts = (flags & 0x100) != 0 ? child.getInt() : duration;
                    int bytes = (flags & 0x200) != 0 ? child.getInt() : size;
                    skip(child, flags, 0x400, 4);
                    skip(child, flags, 0x800, 4);
                    samples.add(new int[] {bytes, lasts});
                }
            }
        }
    }

    private static void skip(ByteBuffer box, int flags, int flag, int bytes) {
        if ((flags & flag) != 0) {
            box.position(box.position() + bytes);
        }
    }

    private boolean handOver(byte[] data, Receiver receiver) throws IOException {
        int start = 0;
        for (int[] sample : samples) {
            ByteBuffer from = ByteBuffer.wrap(data, start, sample[0]);
            // Every length becomes a 4-byte start code.
            ByteBuffer to = ByteBuffer.allocate(sample[0] * 4 / lengthSize + 4);
            boolean key = false;
            while (from.remaining() > lengthSize) {
                int length = 0;
                for (int one = 0; one < lengthSize; one++) {
                    length = length << 8 | from.get() & 255;
                }
                key |= isKey(from.get(from.position()));
                to.putInt(1).put(data, from.position(), length);
                from.position(from.position() + length);
            }
            long timeUs = time * 1000000 / timescale;
            if (!receiver.picture(new Picture(taken(to), timeUs, key))) {
                return false;
            }
            start += sample[0];
            time += sample[1];
        }
        return true;
    }

    /** Whether a picture can be shown without the ones before it. */
    private boolean isKey(byte header) {
        if ("video/avc".equals(mime)) {
            return (header & 31) == 5;
        }
        int kind = header >> 1 & 63;
        return kind >= 16 && kind <= 21;
    }

    private static ByteBuffer child(ByteBuffer box) {
        int size = box.getInt(box.position());
        ByteBuffer child = box.slice();
        child.limit(size);
        box.position(box.position() + size);
        return child.slice();
    }

    private static int name(String text) {
        return text.charAt(0) << 24 | text.charAt(1) << 16 | text.charAt(2) << 8 | text.charAt(3);
    }
}
