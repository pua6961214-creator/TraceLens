package dev.tracelens;

import org.junit.jupiter.api.*;
import org.junit.jupiter.api.io.TempDir;
import java.nio.file.*;
import java.time.*;
import java.util.*;
import java.util.concurrent.*;
import static org.junit.jupiter.api.Assertions.*;
import static dev.tracelens.Agent.*;

class HarnessTest {
    @TempDir Path dir;
    private final Sample sample=TraceLens.fixture(1);
    record Label(String file,String label,List<String> required){}
    @Test void twelveFixturesThroughHarness()throws Exception{
        try(var input=getClass().getResourceAsStream("/labels.json")){
            var labels=JSON.fromJson(new String(input.readAllBytes()),Label[].class);
            assertEquals(12,labels.length);
            for(var test:labels){
                var actions=new ArrayList<String>();
                var example=TraceLens.fixture(Integer.parseInt(test.file.substring(0,2)));
                var report=new Agent(example,UUID.randomUUID().toString(),"rules",dir,List.of(),
                    (a,d,s)->actions.add(a)).run();
                assertEquals(test.label,report.finding().label(),test.file);
                assertTrue(report.evidence().keySet().containsAll(test.required),test.file);
                assertEquals("read_log",actions.getFirst());
                assertEquals(1,Collections.frequency(actions,"read_log"));
            }
        }
    }
    @Test void concurrentIdempotency()throws Exception{
        try(var store=new Store(dir.resolve("queue.db"),Clock.systemUTC());
            var executor=Executors.newVirtualThreadPerTaskExecutor()){
            var ids=ConcurrentHashMap.<String>newKeySet();
            var barrier=new CyclicBarrier(20);
            List<Future<?>> all=new ArrayList<>();
            for(int i=0;i<20;i++)all.add(executor.submit(()->{
                barrier.await();ids.add(store.submit("event1",sample,"rules"));return null;}));
            for(var f:all)f.get(12,TimeUnit.SECONDS);
            assertEquals(1,ids.size());
            assertEquals(1,store.list().size());
            assertThrows(org.springframework.web.server.ResponseStatusException.class,
                ()->store.submit("event1",TraceLens.fixture(2),"rules"));
            assertNotNull(store.claim());assertNull(store.claim());
        }
    }
    @Test void checkpointSurvivesReopen()throws Exception{
        var db=dir.resolve("queue.db");
        String id;
        try(var store=new Store(db,Clock.systemUTC())){
            id=store.submit("event",sample,"rules");
            var first=store.claim();
            store.record(first,"read_log","log",List.of(new Step("read_log",Agent.window("L",sample.log()))));
        }
        try(var store=new Store(db,Clock.systemUTC())){
            store.recoverLocal();
            var second=store.claim();
            assertEquals(2,second.attempt());assertEquals(1,second.checkpoint().size());
            var result=new Agent(sample,id,"rules",dir,second.checkpoint(),(a,d,c)->store.record(second,a,d,c)).run();
            assertTrue(store.complete(second,result,null));
            assertEquals("SUCCEEDED",store.get(id).status());
            assertEquals("compile",store.get(id).report().finding().label());
            assertEquals(1,store.events(id,0).stream().filter(e->e.name().equals("read_log")).count());
            long last=store.events(id,0).getLast().seq();
            assertTrue(store.events(id,last).isEmpty());
        }
    }
    @Test void pausedWorkerCannotOverwriteNewAttempt()throws Exception{
        try(var store=new Store(dir.resolve("pause.db"),Clock.systemUTC())){
            var id=store.submit("pause",sample,"rules");
            var first=store.claim();store.control(id,"pause");assertNull(store.claim());
            store.control(id,"resume");var fresh=store.claim();
            assertFalse(store.complete(first,null,"old"));
            assertThrows(Store.Superseded.class,()->store.record(first,"test","stale",List.of()));
            assertTrue(store.complete(fresh,null,"forced"));
            store.control(id,"retry");assertEquals(3,store.claim().attempt());
            store.control(id,"cancel");assertNull(store.claim());
        }
    }
    @Test void longLog(){
        for(int pos:List.of(0,5000,9999)){
            var line=window("L","normal\n".repeat(pos)+"error: cannot find symbol\n"+"normal\n".repeat(10000-pos));
            assertTrue(line.contains("L"+(pos+1)+" | error:"));assertTrue(line.length()<1200);
        }
    }
    @Test void invalidEvidence(){
        assertNotNull(validate(new Finding("test","x",List.of("L2"),"y"),Set.of("L2")));
        assertNotNull(validate(new Finding("compile","x",List.of("L8"),"y"),Set.of("L2")));
    }
    @Test void conflictBetweenAssertionAndGeneratedCompileLabel(){
        var proposed=new Finding("compile","断言失败",List.of("L2"),"重跑测试");
        var checked=new Finding("test","断言失败",List.of("L2","T2"),"重跑测试");
        assertEquals(checked,Agent.guard(proposed,checked,Map.of("L2","test summary","T2","assertion")));
        assertEquals(proposed,Agent.guard(proposed,checked,Map.of("L2","test summary")));
    }
    @Test void abstainsOnBareExitCodeButKeepsNewConcreteSignals(){
        var proposed=new Finding("compile","失败",List.of("L1"),"复查");
        var uncertain=new Finding("unknown","缺少材料",List.of("L1"),"补充");
        assertEquals(uncertain,Agent.guard(proposed,uncertain,Map.of("L1","Process exited with code 1")));
        assertEquals(uncertain,Agent.guard(proposed,uncertain,Map.of("L1","Tests run: 20, Failures: 3")));
        assertEquals(proposed,Agent.guard(proposed,uncertain,Map.of("L1","error: invalid flag")));
    }
}
