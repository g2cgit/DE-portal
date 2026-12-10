package com.barkr.portal;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import java.nio.file.*;
import java.nio.file.attribute.FileTime;
import java.util.concurrent.atomic.AtomicInteger;
import static org.junit.jupiter.api.Assertions.*;

class RunStateStoreTest {
    @TempDir Path temporary;
    final ObjectMapper json = new ObjectMapper();

    @Test void retriesTemporaryWindowsSharingFailuresWithoutLosingTheLastGoodState() throws Exception {
        Path dir = Files.createDirectory(temporary.resolve("RUN-LOCK"));
        Files.writeString(dir.resolve("run.json"), "{\"id\":\"RUN-LOCK\",\"status\":\"RUNNING\"}");
        AtomicInteger moves = new AtomicInteger(), delays = new AtomicInteger();
        var store = new RunStateStore(json, (source, target) -> {
            if (moves.incrementAndGet() <= 3) {
                assertEquals("RUNNING", json.readTree(dir.resolve("run.json").toFile()).path("status").asText());
                throw new AccessDeniedException(target.toString(), null, "Simulated Windows sharing violation");
            }
            Files.move(source, target, StandardCopyOption.REPLACE_EXISTING);
        }, millis -> delays.incrementAndGet());
        assertTrue(store.write(dir, json.createObjectNode().put("id", "RUN-LOCK").put("status", "PASSED")));
        assertEquals(4, moves.get()); assertEquals(3, delays.get());
        assertEquals("PASSED", store.read(dir).path("status").asText());
        assertFalse(Files.exists(dir.resolve("run.pending.json")));
    }

    @Test void aPersistentStatusFileLockUsesADurableRecoverySnapshotAndLaterCatchesUp() throws Exception {
        Path dir = Files.createDirectory(temporary.resolve("RUN-PENDING"));
        Files.writeString(dir.resolve("run.json"), "{\"id\":\"RUN-PENDING\",\"status\":\"RUNNING\"}");
        var locked = new RunStateStore(json, (source, target) -> {
            if (target.getFileName().toString().equals("run.json")) throw new AccessDeniedException(target.toString());
            Files.move(source, target, StandardCopyOption.REPLACE_EXISTING);
        }, millis -> {});
        var completed = json.createObjectNode().put("id", "RUN-PENDING").put("status", "PASSED");
        completed.putObject("counts").put("records", 10).put("skipped", 10);
        assertFalse(locked.write(dir, completed));
        var recovered = new RunStateStore(json).read(dir);
        assertEquals("PASSED", recovered.path("status").asText());
        assertEquals(10, recovered.path("counts").path("skipped").asInt());
        assertTrue(new RunStateStore(json).write(dir, recovered));
        assertFalse(Files.exists(dir.resolve("run.pending.json")));
    }

    @Test void ignoresIncompleteNewerSnapshotsAndRecoversCompleteLegacyTemporaryFiles() throws Exception {
        Path dir = Files.createDirectory(temporary.resolve("RUN-RECOVER"));
        Files.writeString(dir.resolve("run.json"), "{\"id\":\"RUN-RECOVER\",\"status\":\"RUNNING\"}");
        Files.writeString(dir.resolve("run.pending.json"), "{broken");
        assertEquals("RUNNING", new RunStateStore(json).read(dir).path("status").asText());
        Files.writeString(dir.resolve("run.json.tmp"), "{\"id\":\"RUN-RECOVER\",\"status\":\"PASSED\"}");
        Files.setLastModifiedTime(dir.resolve("run.json.tmp"), FileTime.fromMillis(System.currentTimeMillis() + 1000));
        assertEquals("PASSED", new RunStateStore(json).read(dir).path("status").asText());
    }
}
