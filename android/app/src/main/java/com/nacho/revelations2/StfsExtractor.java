package com.nacho.revelations2;

import java.io.BufferedOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;

/**
 * Minimal read-only STFS (CON/LIVE/PIRS) extractor for the user's own
 * Revelations 2 Episode 1 package. The launcher uses it so the whole
 * Xbox package (the single extensionless ~1.79 GB STFS file) can simply
 * be dropped into /sdcard/Revelations2/: on first open it extracts
 * default.xex + nativeXenon/ (in fact every file in the package) next
 * to it, no split archives and no manual extraction on the phone. No
 * game data is bundled in the APK.
 *
 * Episode 2-4 / extra DLCs are separate STFS packages with the same
 * Title ID but marketplace content type (0x00000002) instead of the
 * XBLA base type (0x000D0000). They are recognised only so the launcher
 * can log/ignore them for now; mounting episodic DLC is future work
 * and must not break the base extraction.
 *
 * Block mapping follows the standard STFS layout (hash tables every
 * 0xAA data blocks, duplicated tables in "male" packages).
 */
final class StfsExtractor {
    static final int REV2_TITLE_ID = 0x5841144C;
    /** XBLA base package (Episode 1). */
    static final int CONTENT_TYPE_XBLA = 0x000D0000;
    /** Marketplace DLC (episodes 2-4, extras): ignored for now. */
    static final int CONTENT_TYPE_DLC = 0x00000002;

    interface Progress {
        void onProgress(String fileName, long doneBytes, long totalBytes);
    }

    private final RandomAccessFile raf;
    private final int blockSep;
    private final int fileTableBlockCount;
    private final int fileTableBlock;
    private final long allocatedBlocks;
    private final long firstHashOffset;
    private final int sex; // 0 = female (single hash tables), 1 = male
    private final int step0;
    private final int step1;
    private final int topLevel;

    private static final class Entry {
        String name;
        boolean directory;
        boolean consecutive;
        int startBlock;
        int parent;
        long size;
    }

    private StfsExtractor(RandomAccessFile raf) throws IOException {
        this.raf = raf;
        byte[] header = new byte[0x10000];
        raf.seek(0);
        raf.readFully(header);
        String magic = new String(header, 0, 4, StandardCharsets.US_ASCII);
        if (!magic.equals("CON ") && !magic.equals("LIVE")
                && !magic.equals("PIRS")) {
            throw new IOException("não é um pacote STFS (" + magic + ")");
        }
        int titleId = u32(header, 0x360);
        if (titleId != REV2_TITLE_ID) {
            throw new IOException(String.format(
                    "pacote de outro jogo (Title ID %08X)", titleId));
        }
        long headerSize = u32(header, 0x340) & 0xFFFFFFFFL;
        int vd = 0x379;
        blockSep = header[vd + 2] & 0xFF;
        fileTableBlockCount = (header[vd + 3] & 0xFF)
                | ((header[vd + 4] & 0xFF) << 8);
        fileTableBlock = i24le(header, vd + 5);
        allocatedBlocks = u32(header, vd + 0x1C) & 0xFFFFFFFFL;
        sex = (~blockSep) & 1;
        step0 = sex == 0 ? 0xAB : 0xAC;
        step1 = sex == 0 ? 0x718F : 0x723A;
        firstHashOffset = (headerSize + 0xFFF) & 0xFFFFF000L;
        topLevel = allocatedBlocks <= 0xAA ? 0
                : (allocatedBlocks <= 0x70E4 ? 1 : 2);
    }

    /**
     * Content type of an STFS package for this title, or -1 when the
     * file is not an STFS package of Revelations 2 at all. Header
     * layout: magic at 0, content type at 0x344, Title ID at 0x360.
     */
    static int rev2ContentType(File file) {
        if (!file.isFile() || file.length() < 0x10000) {
            return -1;
        }
        try (RandomAccessFile raf = new RandomAccessFile(file, "r")) {
            byte[] head = new byte[0x364];
            raf.readFully(head);
            String magic = new String(head, 0, 4, StandardCharsets.US_ASCII);
            if (!magic.equals("CON ") && !magic.equals("LIVE")
                    && !magic.equals("PIRS")) {
                return -1;
            }
            if (u32(head, 0x360) != REV2_TITLE_ID) {
                return -1;
            }
            return u32(head, 0x344);
        } catch (IOException e) {
            return -1;
        }
    }

    /** True for the Episode 1 base package (XBLA content type). */
    static boolean isRev2Package(File file) {
        return rev2ContentType(file) == CONTENT_TYPE_XBLA;
    }

    /** True for an episodic DLC package of this title (ignored). */
    static boolean isRev2DlcPackage(File file) {
        return rev2ContentType(file) == CONTENT_TYPE_DLC;
    }

    /**
     * Extracts every file in the base package (default.xex,
     * nativeXenon/**, arcadeinfo.xml, icons) into outDir. Files already
     * present with the right size are left untouched, so rerunning is
     * cheap and an interrupted extraction resumes. Returns bytes
     * written.
     */
    static long extractGameFiles(File packageFile, File outDir,
                                 Progress progress) throws IOException {
        try (RandomAccessFile raf = new RandomAccessFile(packageFile, "r")) {
            StfsExtractor stfs = new StfsExtractor(raf);
            List<Entry> entries = stfs.fileTable();
            List<Entry> wanted = new ArrayList<>();
            List<String> wantedPaths = new ArrayList<>();
            long total = 0;
            for (int i = 0; i < entries.size(); i++) {
                Entry entry = entries.get(i);
                if (entry.directory) {
                    continue;
                }
                String path = pathOf(entries, i);
                if (!isWanted(path)) {
                    continue;
                }
                File target = new File(outDir, path);
                if (target.isFile() && target.length() == entry.size) {
                    continue;
                }
                wanted.add(entry);
                wantedPaths.add(path);
                total += entry.size;
            }
            long done = 0;
            for (int i = 0; i < wanted.size(); i++) {
                Entry entry = wanted.get(i);
                String path = wantedPaths.get(i);
                File target = new File(outDir, path);
                File parent = target.getParentFile();
                if (parent != null && !parent.isDirectory()
                        && !parent.mkdirs()) {
                    throw new IOException("não consegui criar " + parent);
                }
                // Write to a temp name first so an interrupted extraction
                // never leaves a half file that looks complete.
                File tmp = new File(target.getPath() + ".part");
                final long base = done;
                final long totalBytes = total;
                stfs.extractFile(entry, tmp, written -> {
                    if (progress != null) {
                        progress.onProgress(path, base + written, totalBytes);
                    }
                });
                if (target.exists() && !target.delete()) {
                    throw new IOException("não consegui substituir " + target);
                }
                if (!tmp.renameTo(target)) {
                    throw new IOException("não consegui finalizar " + target);
                }
                done += entry.size;
            }
            if (progress != null) {
                progress.onProgress("", total, total);
            }
            return done;
        }
    }

    private static boolean isWanted(String path) {
        // Everything in the Episode 1 package: MT Framework loads
        // nativeXenon/** (arc/sound/data/movie/...), and the root
        // files (arcadeinfo.xml, achievement/dashboard art) are tiny.
        // Extracting the whole package also keeps the on-device tree
        // identical to a desktop extraction of the same package.
        return true;
    }

    private static String pathOf(List<Entry> entries, int index)
            throws IOException {
        List<String> parts = new ArrayList<>();
        int at = index;
        while (at != -1) {
            if (at < 0 || at >= entries.size() || parts.size() > 16) {
                throw new IOException("tabela de arquivos do pacote inválida");
            }
            String name = entries.get(at).name;
            if (name.isEmpty() || name.contains("/") || name.contains("\\")
                    || name.equals(".") || name.equals("..")) {
                throw new IOException("nome inválido no pacote: " + name);
            }
            parts.add(0, name);
            at = entries.get(at).parent;
        }
        return String.join("/", parts);
    }

    private List<Entry> fileTable() throws IOException {
        List<Entry> entries = new ArrayList<>();
        int block = fileTableBlock;
        for (int t = 0; t < fileTableBlockCount; t++) {
            byte[] data = readBlock(block);
            for (int i = 0; i < 0x40; i++) {
                int e = i * 0x40;
                int flags = data[e + 0x28] & 0xFF;
                int nameLength = flags & 0x3F;
                if (nameLength == 0) {
                    continue;
                }
                Entry entry = new Entry();
                entry.name = new String(data, e, nameLength,
                        StandardCharsets.ISO_8859_1);
                entry.directory = (flags & 0x80) != 0;
                entry.consecutive = (flags & 0x40) != 0;
                entry.startBlock = i24le(data, e + 0x2F);
                entry.parent = (short) ((data[e + 0x32] << 8)
                        | (data[e + 0x33] & 0xFF));
                entry.size = u32(data, e + 0x34) & 0xFFFFFFFFL;
                entries.add(entry);
            }
            block = nextBlock(block);
        }
        return entries;
    }

    private interface Written {
        void onWritten(long bytes);
    }

    private void extractFile(Entry entry, File out, Written written)
            throws IOException {
        long remaining = entry.size;
        int block = entry.startBlock;
        long done = 0;
        int index = 0;
        try (OutputStream stream = new BufferedOutputStream(
                new FileOutputStream(out), 256 * 1024)) {
            while (remaining > 0) {
                byte[] data = readBlock(block);
                int chunk = (int) Math.min(0x1000, remaining);
                stream.write(data, 0, chunk);
                remaining -= chunk;
                done += chunk;
                index++;
                if (written != null && (index & 0x3FF) == 0) {
                    written.onWritten(done);
                }
                if (remaining <= 0) {
                    break;
                }
                block = entry.consecutive
                        ? entry.startBlock + index : nextBlock(block);
            }
        }
        if (written != null) {
            written.onWritten(done);
        }
    }

    // --- STFS block mapping -------------------------------------------------

    private long backingDataBlock(long n) {
        long r = (((n + 0xAA) / 0xAA) << sex) + n;
        if (n < 0xAA) {
            return r;
        }
        if (n < 0x70E4) {
            return r + (((n + 0x70E4) / 0x70E4) << sex);
        }
        return (1L << sex) + r + (((n + 0x70E4) / 0x70E4) << sex);
    }

    private long blockAddress(long n) {
        return (backingDataBlock(n) << 12) + firstHashOffset;
    }

    private long l0HashBlock(long n) {
        if (n < 0xAA) {
            return 0;
        }
        long num = (n / 0xAA) * step0;
        num += ((n / 0x70E4) + 1) << sex;
        if (n < 0x70E4) {
            return num;
        }
        return num + (1L << sex);
    }

    private long l1HashBlock(long n) {
        if (n < 0x70E4) {
            return step0;
        }
        return (1L << sex) + (n / 0x70E4) * step1;
    }

    private long hashEntryAddress(long n) throws IOException {
        long address = (l0HashBlock(n) << 12) + firstHashOffset
                + (n % 0xAA) * 0x18;
        if (sex == 1) {
            if (topLevel == 0) {
                address += (blockSep & 2) << 0xB;
            } else if (topLevel == 1) {
                long top = (l1HashBlock(0) << 12) + firstHashOffset;
                byte[] status = readAt(top + (n / 0xAA) * 0x18 + 0x14, 1);
                address += (status[0] & 0x40) << 6;
            } else {
                throw new IOException("pacote STFS male nível 2 não suportado");
            }
        }
        return address;
    }

    private int nextBlock(int n) throws IOException {
        byte[] entry = readAt(hashEntryAddress(n), 0x18);
        return i24be(entry, 0x15);
    }

    private byte[] readAt(long offset, int size) throws IOException {
        byte[] buffer = new byte[size];
        raf.seek(offset);
        raf.readFully(buffer);
        return buffer;
    }

    private byte[] readBlock(int n) throws IOException {
        return readAt(blockAddress(n), 0x1000);
    }

    private static int u32(byte[] b, int offset) {
        return ((b[offset] & 0xFF) << 24) | ((b[offset + 1] & 0xFF) << 16)
                | ((b[offset + 2] & 0xFF) << 8) | (b[offset + 3] & 0xFF);
    }

    private static int i24le(byte[] b, int offset) {
        return (b[offset] & 0xFF) | ((b[offset + 1] & 0xFF) << 8)
                | ((b[offset + 2] & 0xFF) << 16);
    }

    private static int i24be(byte[] b, int offset) {
        return ((b[offset] & 0xFF) << 16) | ((b[offset + 1] & 0xFF) << 8)
                | (b[offset + 2] & 0xFF);
    }
}
