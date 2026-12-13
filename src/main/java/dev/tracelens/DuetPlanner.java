package dev.tracelens;

import com.google.gson.JsonObject;
import java.net.URI;
import java.net.http.*;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.*;
import java.util.function.BiConsumer;
import static dev.tracelens.Agent.*;

/** An immutable snapshot per role. Only the Java harness can invoke the read-only tools. */
final class DuetPlanner implements Planner {
    static final String URL=System.getenv().getOrDefault("TL_DUET_URL","http://127.0.0.1:18791");
    private static final HttpClient CLIENT=HttpClient.newBuilder().connectTimeout(Duration.ofSeconds(2)).build();
    private final BiConsumer<String,String> save;
    private final List<String> available=new ArrayList<>();
    private final Recorder recorder;

    DuetPlanner(Sample sample,BiConsumer<String,String> save,Recorder recorder){
        this.save=save;
        this.recorder=recorder;
        if(sample.diff()!=null&&!sample.diff().isBlank())available.add("read_diff");
        if(sample.tests()!=null&&!sample.tests().isBlank())available.add("read_tests");
    }
    static JsonObject status(){
        try{
            var req=HttpRequest.newBuilder(URI.create(URL+"/health")).timeout(Duration.ofSeconds(3)).build();
            var r=CLIENT.send(req,HttpResponse.BodyHandlers.ofString());
            if(r.statusCode()==200 && r.body().contains("tracelens-duet"))return JSON.fromJson(r.body(),JsonObject.class);
            return new JsonObject();
        }catch(Exception e){return new JsonObject();}
    }
    static JsonObject post(String endpoint,Object body){
        var req=HttpRequest.newBuilder(URI.create(URL+endpoint)).timeout(Duration.ofSeconds(165))
            .header("Content-Type","application/json")
            .POST(HttpRequest.BodyPublishers.ofString(JSON.toJson(body),StandardCharsets.UTF_8)).build();
        try{
            var r=CLIENT.send(req,HttpResponse.BodyHandlers.ofString());
            // A paused attempt can still occupy a Python slot. Yield briefly before resuming.
            for(int i=0;r.statusCode()==503 && i<8;i++){
                Thread.sleep(350L*(i+1));
                r=CLIENT.send(req,HttpResponse.BodyHandlers.ofString());
            }
            if(r.statusCode()!=200)throw new IllegalStateException("Python 协作服务返回 "+r.statusCode()+"，请检查模型响应或稍后重试");
            return JSON.fromJson(r.body(),JsonObject.class);
        }catch(java.io.IOException e){throw new IllegalStateException("Python 协作服务不可用，请检查服务后重试",e);}
        catch(InterruptedException e){Thread.currentThread().interrupt();throw new IllegalStateException("协作已中断",e);}
    }
    public JsonObject decide(List<Step> steps){
        Map<String,String> observations=new LinkedHashMap<>();
        List<JsonObject> board=new ArrayList<>();
        for(var s:steps){
            if(s.action().startsWith("read_"))observations.put(s.action(),s.result());
            if(Set.of("analyst","reviewer").contains(s.action()))board.add(JSON.fromJson(s.result(),JsonObject.class));
        }
        if(!observations.containsKey("read_log"))return RulePlanner.read("read_log");
        while(true){
            if(!board.isEmpty()){
                String probe=board.getLast().get("probe").getAsString();
                if(!probe.equals("finish")&&!observations.containsKey(probe)){
                    if(!available.contains(probe))throw new IllegalStateException("补查请求超出本次可用材料");
                    return RulePlanner.read(probe);
                }
                if(board.size()>=2&&(probe.equals("finish")||board.size()>=3))break;
            }
            String role=board.isEmpty()?"analyst":"reviewer";
            var result=post("/turn",Map.of("observations",observations,"history",board,"available",available));
            if(!role.equals(result.get("role").getAsString()))throw new IllegalStateException("协作角色与当前阶段不匹配");
            board.add(result);
            save.accept(role,JSON.toJson(result));
        }
        var resolution=post("/resolve",Map.of("history",board));
        // Resolution is an event, not a tool observation. Keep the role snapshots at the checkpoint.
        var snapshot=new ArrayList<>(steps);
        int stored=(int)steps.stream().filter(s->Set.of("analyst","reviewer").contains(s.action())).count();
        for(int i=stored;i<board.size();i++){
            var entry=board.get(i);
            snapshot.add(new Step(entry.get("role").getAsString(),JSON.toJson(entry)));
        }
        recorder.record("consensus",resolution.get("state").getAsString(),snapshot);
        var decision=RulePlanner.read("finish");
        decision.add("args",resolution);
        return decision;
    }
}
