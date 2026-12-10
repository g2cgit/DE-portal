package com.barkr.portal;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.file.*;
import java.time.Instant;
import java.util.*;

/** Keep a complete status snapshot even when Windows briefly locks run.json. */
final class RunStateStore {
    @FunctionalInterface interface Replacer { void replace(Path source, Path target) throws IOException; }
    @FunctionalInterface interface Delay { void pause(long millis) throws InterruptedException; }
    private final ObjectMapper json;
    private final Replacer replacer;
    private final Delay delay;

    RunStateStore(ObjectMapper json) { this(json, RunStateStore::replace, Thread::sleep); }
    RunStateStore(ObjectMapper json, Replacer replacer, Delay delay) { this.json = json; this.replacer = replacer; this.delay = delay; }

    boolean write(Path dir, ObjectNode run) throws IOException {
        Path temporary = Files.createTempFile(dir, ".run-", ".tmp");
        try {
            ObjectNode snapshot = run.deepCopy();
            snapshot.put("stateSavedAt", Instant.now().toString());
            byte[] bytes = json.writerWithDefaultPrettyPrinter().writeValueAsBytes(snapshot);
            try (FileChannel channel = FileChannel.open(temporary, StandardOpenOption.WRITE, StandardOpenOption.TRUNCATE_EXISTING)) {
                ByteBuffer buffer = ByteBuffer.wrap(bytes);
                while (buffer.hasRemaining()) channel.write(buffer);
                channel.force(true);
            }
            for (int attempt = 0; attempt < 6; attempt++) {
                try {
                    replacer.replace(temporary, dir.resolve("run.json"));
                    for (String stale : List.of("run.pending.json", "run.json.tmp")) {
                        try { Files.deleteIfExists(dir.resolve(stale)); } catch (IOException ignored) { /* The canonical snapshot is already durable. */ }
                    }
                    return true;
                } catch (FileSystemException locked) {
                    if (attempt == 5) break;
                    try { delay.pause(25L << attempt); }
                    catch (InterruptedException interrupted) { Thread.currentThread().interrupt(); break; }
                }
            }
            // Keep consuming loader/report events. This snapshot is recovered on restart.
            replacer.replace(temporary, dir.resolve("run.pending.json"));
            return false;
        } finally { Files.deleteIfExists(temporary); }
    }

    ObjectNode read(Path dir) throws IOException {
        List<Path> candidates = new ArrayList<>();
        for (String name : List.of("run.json", "run.pending.json", "run.json.tmp")) {
            Path path = dir.resolve(name);
            if (Files.isRegularFile(path) && !Files.isSymbolicLink(path)) candidates.add(path);
        }
        ObjectNode newest = null;
        Instant newestAt = Instant.MIN;
        for (Path path : candidates) {
            try {
                var value = json.readTree(path.toFile());
                if (value instanceof ObjectNode run && run.path("id").asText().equals(dir.getFileName().toString())) {
                    Instant savedAt = run.hasNonNull("stateSavedAt") ? Instant.parse(run.path("stateSavedAt").asText()) : Instant.ofEpochMilli(modified(path));
                    if (savedAt.isAfter(newestAt)) { newest = run; newestAt = savedAt; }
                }
            } catch (IOException | RuntimeException ignored) { /* Try the previous complete snapshot. */ }
        }
        if (newest != null) return newest;
        throw new IOException("No readable run status snapshot in " + dir);
    }

    private static long modified(Path path) { try { return Files.getLastModifiedTime(path).toMillis(); } catch (IOException e) { return 0; } }
    private static void replace(Path source, Path target) throws IOException {
        try { Files.move(source, target, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE); }
        catch (AtomicMoveNotSupportedException unsupported) { Files.move(source, target, StandardCopyOption.REPLACE_EXISTING); }
    }
}
