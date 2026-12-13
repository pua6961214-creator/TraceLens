package dev.tracelens;

import com.google.gson.*;
import java.net.URI;
import java.net.http.*;
import java.nio.*;
import java.nio.charset.StandardCharsets;
import java.security.*;
import java.sql.*;
import java.time.Duration;
import java.util.*;
import static dev.tracelens.Agent.JSON;

/** Exact cosine search over normalized local embeddings. Cache only documents, never queries. */
final class VectorIndex {
    private static final String MODEL="tracelens-embed";
    private static final String MODEL_VERSION="Qwen3-Embedding-0.6B-Q8_0/06507c7b/v1";
    private static final String INSTRUCTION="Instruct: Given a software failure, retrieve relevant troubleshooting notes.\nQuery: ";
    private static final int DIM=1024;
    private static final HttpClient HTTP=HttpClient.newBuilder().connectTimeout(Duration.ofMillis(650)).build();
    private final Store store;
    private final String endpoint;

    VectorIndex(Store store,String endpoint) {
        this.store=store;
        this.endpoint=endpoint.replaceAll("/+$","");
        store.tx(()->{
            store.write("""
                CREATE TABLE IF NOT EXISTS memory_vectors(
                    note_id CHAR(36) PRIMARY KEY,
                    fingerprint CHAR(64) NOT NULL,
                    embedding BLOB NOT NULL)
                """+(store.shared()?" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4":""));
            return null;
        });
    }
    boolean ready(){
        if(endpoint.isBlank())return false;
        try {
            var req=HttpRequest.newBuilder(URI.create(endpoint+"/v1/models")).timeout(Duration.ofMillis(750)).GET().build();
            var reply=HTTP.send(req,HttpResponse.BodyHandlers.ofString());
            if(reply.statusCode()!=200)return false;
            for(var item:JsonParser.parseString(reply.body()).getAsJsonObject().getAsJsonArray("data"))
                if(MODEL.equals(item.getAsJsonObject().get("id").getAsString()))return true;
        } catch(InterruptedException e){Thread.currentThread().interrupt();}
        catch(Exception ignored){/* Leave keyword search available when the local model is offline. */}
        return false;
    }
    void delete(String id) throws SQLException {
        store.write("DELETE FROM memory_vectors WHERE note_id=?",id);
    }
    private static String fingerprint(String text){
        try{
            return HexFormat.of().formatHex(MessageDigest.getInstance("SHA-256")
               .digest((MODEL_VERSION+"\n"+text).getBytes(StandardCharsets.UTF_8)));
        }catch(NoSuchAlgorithmException e){throw new IllegalStateException(e);}
    }
    private static String clip(String text,int limit){
        String clean=text.replace("<|","＜|").strip();
        int n=clean.codePointCount(0,clean.length());
        return n<=limit?clean:clean.substring(0,clean.offsetByCodePoints(0,limit));
    }
    private static float[] normalized(float[] vec){
        if(vec==null||vec.length!=DIM)throw new IllegalArgumentException("Embedding dimension");
        double norm=0;
        for(float x:vec)norm+=(double)x*x;
        if(!Double.isFinite(norm)||norm<=0)throw new IllegalArgumentException("Invalid vector");
        norm=Math.sqrt(norm);
        for(int i=0;i<vec.length;i++)vec[i]/=norm;
        return vec;
    }
    private static byte[] pack(float[] vec){
        var bytes=ByteBuffer.allocate(DIM*Float.BYTES).order(ByteOrder.LITTLE_ENDIAN);
        bytes.asFloatBuffer().put(vec);
        return bytes.array();
    }
    private static float[] unpack(byte[] bytes){
        if(bytes.length!=DIM*Float.BYTES)return null;
        var vec=new float[DIM];
        ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer().get(vec);
        try{return normalized(vec);}catch(IllegalArgumentException invalid){return null;}
    }
    private float[][] embed(List<String> text,long deadline) throws Exception {
        var remaining=deadline-System.nanoTime();
        if(remaining<=0)throw new HttpTimeoutException("Index budget exhausted");
        var req=HttpRequest.newBuilder(URI.create(endpoint+"/v1/embeddings"))
            .timeout(Duration.ofNanos(remaining))
            .header("Content-Type","application/json")
            .POST(HttpRequest.BodyPublishers.ofString(JSON.toJson(Map.of(
                "model",MODEL,"input",text,"encoding_format","float")))).build();
        var reply=HTTP.send(req,HttpResponse.BodyHandlers.ofString());
        if(reply.statusCode()!=200)throw new IllegalStateException("Embedding service unavailable");
        var data=JsonParser.parseString(reply.body()).getAsJsonObject().getAsJsonArray("data");
        if(data.size()!=text.size())throw new IllegalStateException("Incomplete vectors");
        float[][] vectors=new float[text.size()][];
        for(var row:data){
            var obj=row.getAsJsonObject();
            int index=obj.get("index").getAsInt();
            if(index<0||index>=vectors.length||vectors[index]!=null)throw new IllegalArgumentException("Invalid index");
            vectors[index]=normalized(JSON.fromJson(obj.get("embedding"),float[].class));
        }
        return vectors;
    }

    private record Document(Memory.Note note,String text,String fingerprint){}
    private static Document document(Memory.Note n){
        String text=clip(n.title()+"\n"+n.body(),240);
        return new Document(n,text,fingerprint(text));
    }

    // All HTTP calls happen outside SQL transactions. Lock an existing note before
    // caching its result so concurrent deletion cannot leave an orphan vector.
    private boolean cache(Document doc,float[] vector){
        return store.tx(()->{
            String id=doc.note().id();
            if(!doc.note().builtin()){
                try(var stmt=store.query("SELECT note_id FROM memory_notes WHERE note_id=?"+(store.shared()?" FOR UPDATE":""),id);
                    var rows=stmt.executeQuery()){
                    if(!rows.next())return false;
                }
            }
            String sql="INSERT INTO memory_vectors(note_id,fingerprint,embedding) VALUES(?,?,?) "+
                (store.shared()?"ON DUPLICATE KEY UPDATE fingerprint=?, embedding=?":
                                "ON CONFLICT(note_id) DO UPDATE SET fingerprint=?, embedding=?");
            var packed=pack(vector);
            store.write(sql,id,doc.fingerprint(),packed,doc.fingerprint(),packed);
            return true;
        });
    }

    /** Small, exact index: rank all cached cards, lazily populate at most 12 new cards
     * per query. A failed, malformed or late inference falls back to lexical ranking. */
    Map<String,Double> similarities(String query,List<Memory.Note> notes){
        if(query.isBlank()||notes.isEmpty()||endpoint.isBlank())return Map.of();
        var deadline=System.nanoTime()+Duration.ofSeconds(8).toNanos();
        try{
            var docs=new LinkedHashMap<String,Document>();
            for(var n:notes)docs.put(n.id(),document(n));
            final float[] q=embed(List.of(INSTRUCTION+clip(query,220)),deadline)[0];
            var scores=new HashMap<String,Double>();
            store.tx(()->{
                try(var stmt=store.query("SELECT note_id,fingerprint,embedding FROM memory_vectors");
                    var rows=stmt.executeQuery()){
                    while(rows.next()){
                        var id=rows.getString(1);
                        var d=docs.get(id);
                        if(d==null||!rows.getString(2).equals(d.fingerprint()))continue;
                        float[] vec=unpack(rows.getBytes(3));
                        if(vec!=null)scores.put(id,cosine(q,vec));
                    }
                }
                return null;
            });
            var missing=docs.values().stream().filter(d->!scores.containsKey(d.note().id())).limit(12).toList();
            for(int offset=0;offset<missing.size();offset+=4){
                var batch=missing.subList(offset,Math.min(offset+4,missing.size()));
                var vecs=embed(batch.stream().map(Document::text).toList(),deadline);
                for(int i=0;i<batch.size();i++){
                    var d=batch.get(i);
                    if(cache(d,vecs[i]))scores.put(d.note().id(),cosine(q,vecs[i]));
                }
            }
            return scores;
        }catch(InterruptedException e){Thread.currentThread().interrupt();}
        catch(Exception unavailable){
            // No raw note text or model response should be written to application logs.
            org.slf4j.LoggerFactory.getLogger(VectorIndex.class).debug("Using keyword retrieval ({})",unavailable.getClass().getSimpleName());
        }
        return Map.of();
    }
    private static double cosine(float[] a,float[] b){
        double score=0;
        for(int i=0;i<a.length;i++)score+=(double)a[i]*b[i];
        return Math.clamp(score,-1.0,1.0);
    }
}
