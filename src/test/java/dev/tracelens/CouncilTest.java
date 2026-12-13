package dev.tracelens;

import java.util.*;
import java.util.function.*;
import com.google.gson.JsonObject;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;
import static dev.tracelens.Agent.*;

class CouncilTest {
    final Sample sample=TraceLens.fixture(1);
    final List<Step> trace=new ArrayList<>();
    final List<JsonObject> calls=new ArrayList<>();

    JsonObject infer(String url,Object data){
        assertEquals("/council",url);
        var p=JSON.toJsonTree(data).getAsJsonObject();
        calls.add(p);
        int round=p.get("round").getAsInt();
        String role=p.get("role").getAsString();
        assertEquals(round==1?0:2,p.getAsJsonArray("history").size());
        assertEquals(round==2,p.getAsJsonObject("observations").has("read_diff"));
        return JSON.toJsonTree(new CouncilPlanner.Opinion(role+"-model",role,round,"compile","报错包含符号缺失",
                round==1?List.of("L2"):List.of("L2","D2"),round==1?"read_diff":"finish","重新编译",null,null)).getAsJsonObject();
    }
    CouncilPlanner worker(BiFunction<String,Object,JsonObject> fn){
        return new CouncilPlanner(sample,(k,v)->trace.add(new Step(k,v)),null,fn);
    }
    void init(){
        assertEquals("read_log",worker(this::infer).decide(List.of()).get("tool").getAsString());
        trace.add(new Step("read_log",window("L",sample.log())));
    }
    @Test void blindFirstRoundAndResume(){
        init();
        assertEquals("read_diff",worker(this::infer).decide(List.copyOf(trace)).get("tool").getAsString());
        assertEquals(2,calls.size());
        assertEquals(calls.get(0).get("observations"),calls.get(1).get("observations"));
        trace.add(new Step("read_diff",window("D",sample.diff())));
        // Transfer to a fresh worker after the analyst has submitted its rebuttal.
        assertThrows(Store.Superseded.class,()->worker((url,data)->{
            if(calls.size()==3)throw new Store.Superseded();
            return infer(url,data);
        }).decide(List.copyOf(trace)));
        var result=worker(this::infer).decide(List.copyOf(trace));
        assertEquals(4,calls.size());
        assertEquals(calls.get(2).get("history"),calls.get(3).get("history"));
        assertEquals("compile",result.getAsJsonObject("args").get("label").getAsString());
        assertEquals("agreed",trace.getLast().result());
        assertEquals(result,worker(this::infer).decide(List.copyOf(trace)));
        assertEquals(4,calls.size());
        assertEquals(1,trace.stream().filter(x->x.action().equals("consensus")).count());
    }
    @Test void keepDisagreement(){
        init();
        worker(this::infer).decide(List.copyOf(trace));
        trace.add(new Step("read_diff",window("D",sample.diff())));
        var reply=worker((url,data)->{
            var r=infer(url,data);
            if(r.get("role").getAsString().equals("reviewer"))r.addProperty("label","unknown");
            return r;
        }).decide(List.copyOf(trace));
        assertEquals("unknown",reply.getAsJsonObject("args").get("label").getAsString());
        assertEquals("conflict",trace.getLast().result());
    }
    @Test void rejectUnseenEvidenceAndUnavailableProbe(){
        for(String field:List.of("evidence","probe","model")){
            trace.clear();init();
            assertThrows(IllegalStateException.class,()->worker((url,data)->{
                var r=infer(url,data);
                switch(field){
                    case "evidence" -> r.add("evidence",JSON.toJsonTree(List.of("L2","D2")));
                    case "probe" -> r.addProperty("probe","read_tests");
                    case "model" -> r.addProperty("model","same model");
                }
                return r;
            }).decide(List.copyOf(trace)));
        }
    }
    @Test void importAndSyntaxErrorsAreDifferent(){
        var rule=new RulePlanner();
        String message="Traceback (most recent call last):\nModuleNotFoundError: No module named 'parser'";
        var answer=rule.decide(List.of(new Step("read_log",window("L",message)))).getAsJsonObject("args");
        assertEquals("dependency",answer.get("label").getAsString());
        assertEquals("L2",answer.getAsJsonArray("evidence").get(0).getAsString());
        assertEquals("unknown",rule.decide(List.of(new Step("read_log","L1 | SyntaxError: missing colon")))
                .getAsJsonObject("args").get("label").getAsString());
    }
}
