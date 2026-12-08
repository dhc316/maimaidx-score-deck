using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Threading;
using System.Web.Script.Serialization;
using System.Runtime.InteropServices;

// Thin wrapper over the original communication library. No camera, game launch,
// signature replacement, SetCheckResult call, or synthesized authentication result.
class PlayerQrBridge {
    static JavaScriptSerializer json = new JavaScriptSerializer();
    // ABI copied from metadata, not guessed: wide strings, Cdecl create, U1 bools.
    static class Native {
        const string Dll="chimelib_dll";
        [DllImport(Dll)] internal static extern IntPtr CCommServAliveCheck_Create();
        [DllImport(Dll)] [return:MarshalAs(UnmanagedType.U1)] internal static extern bool CCommServAliveCheck_Destroy(IntPtr p);
        [DllImport(Dll)] internal static extern void CCommServAliveCheck_startCheck(IntPtr p);
        [DllImport(Dll)] internal static extern void CCommServAliveCheck_cancelCheck(IntPtr p);
        [DllImport(Dll)] internal static extern void CCommServAliveCheck_setConnectPermission(IntPtr p,[MarshalAs(UnmanagedType.U1)]bool value);
        [DllImport(Dll)] internal static extern void CCommServAliveCheck_execute(IntPtr p);
        [DllImport(Dll)] [return:MarshalAs(UnmanagedType.U1)] internal static extern bool CCommServAliveCheck_isBusy(IntPtr p);
        [DllImport(Dll)] [return:MarshalAs(UnmanagedType.U1)] internal static extern bool CCommServAliveCheck_isAlive(IntPtr p);
        [DllImport(Dll)] internal static extern ulong CCommServAliveCheck_getIndex(IntPtr p);
        [DllImport(Dll,CharSet=CharSet.Unicode,CallingConvention=CallingConvention.Cdecl)]
        internal static extern IntPtr CCommGetUserData_Create([MarshalAs(UnmanagedType.LPWStr)]string game,
            [MarshalAs(UnmanagedType.LPWStr)]string chip,[MarshalAs(UnmanagedType.LPWStr)]string common,
            [MarshalAs(UnmanagedType.LPWStr)]string qr,[MarshalAs(UnmanagedType.LPWStr)]string title,
            uint index);
        [DllImport(Dll)] [return:MarshalAs(UnmanagedType.U1)] internal static extern bool CCommGetUserData_Destroy(IntPtr p);
        [DllImport(Dll)] internal static extern void CCommGetUserData_execute(IntPtr p);
        [DllImport(Dll)] [return:MarshalAs(UnmanagedType.U1)] internal static extern bool CCommGetUserData_isEnd(IntPtr p);
        [DllImport(Dll)] internal static extern int CCommGetUserData_getErrorID(IntPtr p);
        [DllImport(Dll)] internal static extern uint CCommGetUserData_getUserID(IntPtr p);
        [DllImport(Dll)] internal static extern IntPtr CCommGetUserData_getToken(IntPtr p);
    }
    static void Emit(object value) { Console.WriteLine(json.Serialize(value)); }
    static bool FormatValid(string qr) {
        if(qr==null || !qr.StartsWith("SGWCMAID",StringComparison.Ordinal) || qr.Length<=20 || qr.Length>4096) return false;
        foreach(char c in qr) if(c<=32 || c>126) return false;
        return true;
    }
    static bool Alive(out ulong index) {
        index=0;
        var check=Native.CCommServAliveCheck_Create();
        if(check==IntPtr.Zero) throw new InvalidOperationException("Native alive-check creation failed");
        try {
            Native.CCommServAliveCheck_setConnectPermission(check,true);
            Native.CCommServAliveCheck_startCheck(check);
            var clock=Stopwatch.StartNew();
            while(clock.ElapsedMilliseconds<15000) {
                Native.CCommServAliveCheck_execute(check);
                if(clock.ElapsedMilliseconds>1000 && !Native.CCommServAliveCheck_isBusy(check)) {
                    index=Native.CCommServAliveCheck_getIndex(check);
                    return Native.CCommServAliveCheck_isAlive(check);
                }
                Thread.Sleep(25);
            }
            return false;
        } finally { Native.CCommServAliveCheck_cancelCheck(check);Native.CCommServAliveCheck_Destroy(check); }
    }
    static int Main(string[] args) {
        Console.OutputEncoding=new System.Text.UTF8Encoding(false);
        try {
            if(args.Length!=1) throw new ArgumentException("Expected one explicit mode");
            if(args[0]=="--alive") {
                ulong index;
                bool ok=Alive(out index);
                Emit(new {gateway_alive=ok,server_index=index,player_login_tested=false,qr_sent=false,camera_used=false});
                return ok?0:2;
            }
            if(args[0]!="--exchange" && args[0]!="--validate-input") throw new ArgumentException("Unknown mode");
            string input=Console.In.ReadToEnd();
            if(input.Length>8192) throw new ArgumentException("Input too large");
            var data=json.Deserialize<Dictionary<string,string>>(input);
            string qr=data.ContainsKey("qr")?data["qr"]:null;
            if(!FormatValid(qr)) {
                Emit(new {ok=false,stage="input",network_attempted=false,error="Invalid login QR format"});
                return 2;
            }
            if(args[0]=="--validate-input") {
                Emit(new {ok=true,format_only=true,authentication_verified=false,network_attempted=false});
                return 0;
            }
            string chip=data.ContainsKey("keychip")?data["keychip"]:null;
            if(String.IsNullOrEmpty(chip) || chip.Length>64) throw new ArgumentException("Missing machine identity");
            // Same prefix check and Remove(0,20) as original CCommQRCode.
            // The gateway, not this parser, validates the actual player credential.
            ulong serverIndex;
            if(!Alive(out serverIndex)) {
                Emit(new {ok=false,stage="gateway",network_attempted=true,qr_sent=false,error="Original gateway alive check failed"});
                return 2;
            }
            if(serverIndex>1) throw new InvalidOperationException("Unexpected original gateway index");
            var comm=Native.CCommGetUserData_Create("MAID",chip,"",qr.Substring(20),"SDGB",(uint)serverIndex);
            if(comm==IntPtr.Zero) throw new InvalidOperationException("Native QR request creation failed");
            try {
                var clock=Stopwatch.StartNew();
                while(!Native.CCommGetUserData_isEnd(comm) && clock.ElapsedMilliseconds<25000) {Native.CCommGetUserData_execute(comm);Thread.Sleep(25);}
                if(!Native.CCommGetUserData_isEnd(comm)) {
                    Emit(new {ok=false,stage="qr_exchange",network_attempted=true,qr_sent=true,error="Timed out; outcome unknown; use a fresh QR"});
                    return 2;
                }
                int error=Native.CCommGetUserData_getErrorID(comm);
                uint userId=Native.CCommGetUserData_getUserID(comm);
                string token=Marshal.PtrToStringAnsi(Native.CCommGetUserData_getToken(comm));
                bool ok=error==0 && userId>0 && !String.IsNullOrEmpty(token);
                // Secret output is read only by the local Python parent over a pipe.
                if(ok) Emit(new {ok=true,stage="qr_exchanged",user_id=userId,token=token,game_session_started=false,score_uploaded=false});
                else Emit(new {ok=false,stage="qr_exchange",error_code=(int)error,error=error.ToString(),game_session_started=false,score_uploaded=false});
                return ok?0:2;
            } finally {Native.CCommGetUserData_Destroy(comm);}
        } catch(Exception error) {
            var root=error.InnerException??error;
            Emit(new {ok=false,stage="library",error_type=root.GetType().Name,hresult=root.HResult,game_session_started=false,score_uploaded=false});
            return 2;
        }
    }
}
