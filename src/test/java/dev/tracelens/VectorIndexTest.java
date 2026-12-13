package dev.tracelens;

import com.google.gson.*;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.*;
import org.junit.jupiter.api.io.TempDir;
import java.net.*;
import java.nio.charset.StandardCharsets;
import java.nio.file.*;
import java.time.Clock;
import java.util.*;
import java.util.concurrent.atomic.AtomicInteger;

import static dev.tracelens.Agent.JSON;
import static org.junit.jupiter.api.Assertions.*;

class VectorIndexTest {
    @TempDir Path dir;
    private HttpServer server;
    private String endpoint;
    private final AtomicInteger queries=new AtomicInteger();
    private final AtomicInteger docs=new AtomicInteger();
    private boolean invalid;

    @BeforeEach void start() throws Exception {
        server=HttpServer.create(new InetSocketAddress("127.0.0.1",0),0);
        endpoint="http://127.0.0.1:"+server.getAddress().getPort();
        server.createContext("/v1/models",e->{
            var data="{\"data\":[{\"id\":\"tracelens-embed\"}]}".getBytes(StandardCharsets.UTF_8);
            e.sendResponseHeaders(200,data.length);
            try(var body=e.getResponseBody()){body.write(data);}
        });
        server.createContext("/v1/embeddings",e->{
            var payload=new String(e.getRequestBody().readAllBytes(),StandardCharsets.UTF_8);
            var req=JsonParser.parseString(payload).getAsJsonObject();
            var input=req.getAsJsonArray("input");
            var rows=new ArrayList<Map<String,Object>>();
            for(int i=input.size()-1;i>=0;i--){
                var s=input.get(i).getAsString();
                if(s.startsWith("Instruct:"))queries.incrementAndGet();else docs.incrementAndGet();
                var vector=new float[invalid?4:1024];
                vector[s.contains("连接池")||s.contains("pool timeout")?0:1]=1;
                rows.add(Map.of("embedding",vector,"index",i));
            }
            var data=JSON.toJson(Map.of("data",rows)).getBytes(StandardCharsets.UTF_8);
            e.sendResponseHeaders(200,data.length);
            try(var body=e.getResponseBody()){body.write(data);}
        });
        server.start();
    }
    @AfterEach void stop(){server.stop(0);}

    private Store open() throws Exception {return new Store(dir.resolve("vec.db"),Clock.systemUTC());}
    private int size(Store store){
        return store.tx(()->{
            try(var s=store.query("SELECT COUNT(*) FROM memory_vectors");var r=s.executeQuery()){
                r.next();return r.getInt(1);
            }
        });
    }
    @Test void semanticOnlyAndDurableCache() throws Exception {
        String noteId;
        try(var s=open()){
            var m=new Memory(s,endpoint);
            assertTrue(m.vectorReady());
            noteId=m.save("数据库连接池耗尽","排查事务与连接泄漏",null).id();
            assertTrue(m.search("pool timeout",3).isEmpty());
            var found=m.retrieve("pool timeout",3).getFirst();
            assertEquals(noteId,found.note().id());
            assertEquals("hybrid",found.source());
            assertEquals(1.0,found.cosine());
            assertEquals(0.0,found.lexical());
            assertEquals(7,docs.get());
            assertEquals(7,size(s));
        }
        try(var s=open()){
            var m=new Memory(s,endpoint);
            assertEquals(noteId,m.retrieve("pool timeout",1).getFirst().note().id());
            assertEquals(7,docs.get());
            assertEquals(2,queries.get());
            m.delete(noteId);
            assertEquals(6,size(s));
            assertTrue(m.retrieve("pool timeout",1).isEmpty());
        }
    }

    @Test void malformedEmbeddingFallsBackToKeywords() throws Exception {
        invalid=true;
        try(var s=open()){
            var m=new Memory(s,endpoint);
            var rows=m.retrieve("Parser.java: cannot find symbol",3);
            assertEquals("lexical",rows.getFirst().source());
            assertEquals("builtin-compile",rows.getFirst().note().id());
            assertEquals(0,size(s));
        }
    }

    @Test void rerankExactSignalAboveGenericCandidates() throws Exception {
        try(var s=open()){
            var m=new Memory(s,endpoint);
            var rows=m.retrieve("UnsupportedClassVersionError",3);
            assertEquals("builtin-jdk",rows.getFirst().note().id());
            assertTrue(rows.getFirst().score()>rows.get(1).score());
            assertTrue(rows.getFirst().lexical()>0);
        }
    }
    @Test void disabledModelDoesNotBlockSavingAndDeleting() throws Exception {
        try(var s=open()){
            var m=new Memory(s,"");
            assertFalse(m.vectorReady());
            var n=m.save("ParserFlow7","重跑前检查构建目录",null);
            assertEquals(n,m.retrieve("ParserFlow7",1).getFirst().note());
            m.delete(n.id());
            assertTrue(m.retrieve("ParserFlow7",1).isEmpty());
            assertTrue(m.retrieve("",1).isEmpty());
        }
    }
}
