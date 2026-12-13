package dev.tracelens;

import com.google.gson.JsonObject;
import java.util.*;
import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import static dev.tracelens.Agent.*;
import static dev.tracelens.PilotPlanner.*;
import static org.junit.jupiter.api.Assertions.*;

class PilotTest {
    Vote vote(String name,String label,String probe,int round){
        return new Vote(name,round,name,false,label,"说明",List.of("L2"),probe,"验证",null,null);
    }
    @Test void earlyAgreementAndSingleBackendCannotSelfValidate(){
        var a=vote("analyst","compile","finish",1);
        var b=vote("reviewer","compile","finish",1);
        var first=merge(a,b,List.of(),Set.of("read_log"),null);
        assertTrue(first.stop().isEmpty());
        var second=merge(vote("analyst","compile","finish",2),vote("reviewer","compile","finish",2),List.of(),Set.of("read_log"),first);
        assertEquals("agreed",second.state());
        assertFalse(second.stop().isEmpty());
        assertNotEquals("agreed",merge(a,a,List.of(),Set.of("read_log"),null).state());
    }
    @Test void disagreementPlansNewEvidenceAndStopsStagnation(){
        Vote a=vote("analyst","compile","finish",1), b=vote("reviewer","unknown","finish",1);
        var first=merge(a,b,List.of("read_diff"),Set.of("read_log"),null);
        assertEquals(List.of("read_diff"),first.actions());
        var second=merge(a,b,List.of(),Set.of("read_log","read_diff"),first);
        assertTrue(second.stop().isBlank());
        var third=merge(a,b,List.of(),Set.of("read_log","read_diff"),second);
        assertTrue(third.stop().contains("无变化"));
        assertEquals("conflict",third.state());
    }
    @Test void resumeAtMissingVoteAndSendOnlyPreviousBrief(){
        var sample=TraceLens.fixture(1);
        List<Step> saved=new ArrayList<>();
        var calls=new AtomicInteger();
        var worker=new PilotPlanner(sample,(k,v)->saved.add(new Step(k,v)),null,(url,data)->{
            var in=JSON.toJsonTree(data).getAsJsonObject();
            int num=in.get("round").getAsInt();
            if(calls.incrementAndGet()==2)throw new Store.Superseded();
            if(num==1)assertEquals("",in.get("brief").getAsString());
            if(num==2){
                assertTrue(in.get("brief").getAsString().contains("分析"));
                assertEquals("read_diff",in.getAsJsonArray("delta").get(0).getAsString());
                assertEquals(1,in.getAsJsonArray("pins").size());
            }
            return JSON.toJsonTree(vote(in.get("role").getAsString(),"compile",num==1?"read_diff":"finish",num)).getAsJsonObject();
        });
        assertEquals("read_log",worker.decide(List.copyOf(saved)).get("tool").getAsString());
        saved.add(new Step("read_log",window("L",sample.log())));
        assertThrows(Store.Superseded.class,()->worker.decide(List.copyOf(saved)));
        assertEquals("read_diff",worker.decide(List.copyOf(saved)).get("tool").getAsString());
        saved.add(new Step("read_diff",window("D",sample.diff())));
        assertEquals("finish",worker.decide(List.copyOf(saved)).get("tool").getAsString());
        assertEquals(4,saved.stream().filter(s->s.action().equals("opinion")).count());
        assertEquals(2,saved.stream().filter(s->s.action().equals("blackboard")).count());
        assertEquals("agreed",saved.getLast().result());
    }
    @Test void compileThenMismatchThenPass(){
        var checks=new AtomicInteger();
        var model=new AtomicInteger();
        var sample=new Sample("test","return a-b;\noldSum();","","5");
        var repair=new Repair(sample,List.of(),(a,d,c)->{},(source,expected)->{
            assertEquals("5",expected);
            int i=checks.getAndIncrement();
            return new Repair.Result(List.of("compile_error","mismatch","passed").get(i),"feedback"+i,200);
        },(url,obj)->{
            int i=model.getAndIncrement();
            assertEquals("feedback"+i,JSON.toJsonTree(obj).getAsJsonObject().get("output").getAsString());
            return JSON.toJsonTree(new Repair.Edit(i==0?2:1,i==0?"sum();":"return a+b;","mock","fix",false)).getAsJsonObject();
        });
        assertEquals("fixed",repair.run().finding().label());
        assertEquals(3,checks.get());
        assertEquals(2,model.get());
    }
    @Test void noPatchForCorrectOrTimedOutCode(){
        for(String status:List.of("passed","timeout")){
            var r=new Repair(new Sample("test","x","","5"),List.of(),(a,d,c)->{},
                    (src,expected)->new Repair.Result(status,"",3),(url,obj)->fail());
            assertEquals(status.equals("passed")?"fixed":"unresolved",r.run().finding().label());
        }
    }
    @Test void invalidReplacementCannotPass(){
        var e=new Repair.Edit(1,"System.out.println(5);","mock","changed",false);
        assertThrows(IllegalArgumentException.class,()->Repair.apply("System.out.println(sum(2,3));",e,1,"5"));
        var count=new AtomicInteger();
        var repair=new Repair(new Sample("demo","return sum(2,3);","","5"),List.of(),(a,d,c)->{},
                (s,t)->new Repair.Result("mismatch","-1",5),(uri,d)->{
                    count.incrementAndGet();return JSON.toJsonTree(e).getAsJsonObject();
                });
        assertEquals("unresolved",repair.run().finding().label());
        assertEquals(3,count.get());
    }
}
