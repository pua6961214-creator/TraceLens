package dev.tracelens;

import java.nio.file.Path;
import java.time.Clock;
import java.util.*;
import java.util.concurrent.*;
import org.junit.jupiter.api.*;
import org.junit.jupiter.api.io.TempDir;
import org.springframework.http.HttpStatus;
import org.springframework.web.server.ResponseStatusException;
import static org.junit.jupiter.api.Assertions.*;

class MemoryTest {
    @TempDir Path dir;

    private Store open() throws Exception {
        return new Store(dir.resolve("test.db"), Clock.systemUTC());
    }

    @Test void chatIsScopedAndOnlyExplicitNotesAreSearchable() throws Exception {
        String job, noteId;
        try (Store store = open()) {
            Memory memory = new Memory(store);
            job = store.submit("a", TraceLens.fixture(1), "rules");
            String other = store.submit("b", TraceLens.fixture(2), "rules");
            memory.append(job, "What happened to oldParserName?", "见 L3", List.of("L3"), 0);
            assertTrue(memory.turns(other).isEmpty());
            assertTrue(memory.search("oldParserName", 10).isEmpty());
            noteId = memory.save("调用点变更", "核对 oldParserName 的调用！", job).id();
        }
        try (Store store = open()) {
            Memory memory = new Memory(store);
            var turns = memory.turns(job);
            assertEquals(1, turns.size());
            assertEquals(List.of("L3"), turns.getFirst().sources());
            var note = memory.search("OLDPARSERNAME()", 1).getFirst();
            assertEquals(job, note.jobId());
            assertEquals(noteId, note.id());
            memory.delete(noteId);
            assertTrue(memory.search("oldParserName", 1).isEmpty());
            assertEquals(turns, memory.turns(job));
        }
    }

    @Test void keywordsIdentifiersAliasesAndReadOnlyBuiltins() throws Exception {
        try (Store store = open()) {
            Memory memory = new Memory(store);
            assertEquals("builtin-compile", memory.search("cannot find symbol", 1).getFirst().id());
            assertEquals("builtin-jdk", memory.search("UnsupportedClassVersionError", 1).getFirst().id());
            assertEquals("builtin-test", memory.search("AssertionFailedError", 1).getFirst().id());
            assertEquals("builtin-python", memory.search("No module named 'pandas'", 1).getFirst().id());
            assertTrue(memory.search("", 20).stream().allMatch(Memory.Note::builtin));
            assertEquals(HttpStatus.FORBIDDEN, assertThrows(ResponseStatusException.class,
                () -> memory.delete("builtin-compile")).getStatusCode());
            var saved = memory.save("方法改名", "项目特有的调用点检查规范", "");
            assertEquals(saved, memory.search("发现方法改名需要怎么处理", 1).getFirst());
            assertEquals(saved, memory.search("", 1).getFirst());
            assertTrue(memory.search("ZXQ_NEVER_THERE", 5).isEmpty());
            var suggestions=memory.relevant("Parser.java error: cannot find symbol normalize",3);
            assertTrue(suggestions.stream().anyMatch(n->n.id().equals("builtin-compile")));
            assertTrue(memory.relevant("Java Demo.java:1: error: reached end of file while parsing",3).isEmpty());
            assertFalse(suggestions.stream().anyMatch(n->n.id().equals("builtin-dependency")));
        }
    }

    @Test void recentWindowKeepsAbsoluteRevision() throws Exception {
        try (Store store = open()) {
            String job = store.submit("a", TraceLens.fixture(1), "rules");
            Memory memory = new Memory(store);
            for (int i = 0; i < 35; i++) memory.append(job, "Q" + i, "A" + i, List.of(), i);
            var turns = memory.turns(job);
            assertEquals(30, turns.size());
            assertEquals(6, turns.getFirst().number());
            assertEquals(35, turns.getLast().number());
            assertEquals(HttpStatus.CONFLICT, assertThrows(ResponseStatusException.class,
                () -> memory.append(job, "stale", "stale", List.of(), turns.size())).getStatusCode());
            assertEquals(36, memory.append(job, "next", "next", List.of(), 35).number());
        }
    }

    @Test void conflictingWritesRejectStaleResponse() throws Exception {
        try (Store store = open(); var executor = Executors.newVirtualThreadPerTaskExecutor()) {
            String job = store.submit("a", TraceLens.fixture(1), "rules");
            Memory memory = new Memory(store);
            CyclicBarrier barrier = new CyclicBarrier(2);
            Callable<Integer> task = () -> {
                barrier.await(5, TimeUnit.SECONDS);
                try {
                    return memory.append(job, "哪个方法？", "parse", List.of("L1"), 0).number();
                } catch (ResponseStatusException e) {
                    return e.getStatusCode().value();
                }
            };
            var one = executor.submit(task);
            var two = executor.submit(task);
            assertEquals(Set.of(1, 409), Set.of(one.get(), two.get()));
            assertEquals(1, memory.turns(job).size());
        }
    }

    @Test void invalidValuesDoNotCreateNotesOrTurns() throws Exception {
        try (Store store = open()) {
            Memory memory = new Memory(store);
            assertThrows(ResponseStatusException.class, () -> memory.save(" ", "content", null));
            assertThrows(ResponseStatusException.class, () -> memory.save("title", "x".repeat(4001), null));
            assertThrows(ResponseStatusException.class, () -> memory.save("title", "body", "missing"));
            assertThrows(ResponseStatusException.class, () -> memory.append("missing", "Q", "A", List.of(), 0));
            assertThrows(ResponseStatusException.class, () -> memory.search("JDK", 0));
            assertTrue(memory.search("", 100).stream().allMatch(Memory.Note::builtin));
        }
    }
}
