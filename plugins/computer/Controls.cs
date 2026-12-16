using System;
using System.IO;
using System.Linq;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;
using System.Web.Script.Serialization;
using System.Windows.Automation;

// 一批共用同一個 MTA 程序。每次從目標視窗重新找元件，操作時核對識別碼。
class Controls {
    [DllImport("user32")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr context);
    [DllImport("user32")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32")] static extern bool IsWindowEnabled(IntPtr hwnd);
    [DllImport("user32")] static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32")] static extern IntPtr GetForegroundWindow();
    [DllImport("user32")] static extern bool GetLastInputInfo(ref Input last);
    [StructLayout(LayoutKind.Sequential)] struct Input { public uint size, tick; }
    public class Request {
        public string op {get;set;} public long hwnd {get;set;} public uint pid {get;set;}
        public string name {get;set;} public string aid {get;set;} public string element {get;set;}
        public string text {get;set;} public int limit {get;set;} public bool activity {get;set;}
    }
    static readonly JavaScriptSerializer Json = new JavaScriptSerializer();
    static string Id(AutomationElement e) { return String.Join(".", e.GetRuntimeId()); }
    static string Short(string s) { return s != null && s.Length > 300 ? s.Substring(0,300) + "…" : s; }
    static T Pattern<T>(AutomationElement e, AutomationPattern kind) where T : class {
        object v; return e.TryGetCurrentPattern(kind,out v) ? v as T : null;
    }
    static object Describe(AutomationElement e, string expected) {
        var c = e.Current; var r = c.BoundingRectangle;
        var value = c.IsPassword ? null : Pattern<ValuePattern>(e, ValuePattern.Pattern);
        var toggle = Pattern<TogglePattern>(e, TogglePattern.Pattern);
        var item = Pattern<SelectionItemPattern>(e, SelectionItemPattern.Pattern);
        string text = value == null ? null : value.Current.Value;
        return new { element=Id(e), name=c.IsPassword ? "密碼欄位" : Short(c.Name), aid=c.AutomationId,
            role=c.ControlType.ProgrammaticName.Replace("ControlType.", ""), enabled=c.IsEnabled,
            box=r.IsEmpty ? null : new int[]{(int)r.X,(int)r.Y,(int)r.Width,(int)r.Height},
            value=Short(text), matches=expected!=null && text==expected,
            selected=item==null ? (bool?)null : item.Current.IsSelected,
            toggle=toggle==null ? null : toggle.Current.ToggleState.ToString() };
    }
    static void Check(Request q, IntPtr h, bool writing) {
        uint pid;
        if(GetWindowThreadProcessId(h,out pid)==0 || pid!=q.pid || IsIconic(h)) throw new Exception("視窗狀態改變，請重新觀察");
        if (!writing) return;
        if(!IsWindowEnabled(h)) throw new Exception("視窗正在等候對話框");
        var last=new Input {size=8};
        if(q.activity && GetForegroundWindow()==h && GetLastInputInfo(ref last) && unchecked((uint)Environment.TickCount-last.tick)<600)
            throw new Exception("使用者正在操作此視窗");
    }
    static object Run(Request q, out byte[] pixels) {
        pixels=null;
        if(q.op=="ping") return new {ready=true, name=q.name};
        IntPtr h = new IntPtr(q.hwnd);
        Check(q,h,false);
        if(q.op=="capture") {
            int width,height;
            pixels=Capture.Read(h,out width,out height);
            return new {width,height};
        }
        var root=AutomationElement.FromHandle(h);
        var conditions = new List<Condition>();
        if(!String.IsNullOrEmpty(q.name)) conditions.Add(new PropertyCondition(AutomationElement.NameProperty,q.name));
        if(!String.IsNullOrEmpty(q.aid)) conditions.Add(new PropertyCondition(AutomationElement.AutomationIdProperty,q.aid));
        Condition filter = conditions.Count==0 ? Automation.ControlViewCondition : conditions.Count==1 ? conditions[0] : new AndCondition(conditions.ToArray());
        bool list=q.op=="controls";
        if(!list && conditions.Count==0 && String.IsNullOrEmpty(q.element)) throw new Exception("請指定元件");
        var items=root.FindAll(TreeScope.Descendants,filter);
        var rows=new List<object>(); AutomationElement target=null;
        foreach(AutomationElement e in items) {
            if (!String.IsNullOrEmpty(q.element) && Id(e)!=q.element) continue;
            if(list) {
                try { rows.Add(Describe(e,null)); } catch(ElementNotAvailableException) { continue; }
                if(rows.Count>=q.limit) break;
            } else {
                if(target!=null) throw new Exception("有同名元件，請用 controls 取得 element 再指定");
                target=e;
            }
        }
        if(list) return new {controls=rows, total=items.Count};
        if(q.op=="read") return target==null ? null : Describe(target,q.text);
        if(target==null) throw new Exception("元件已變更，請重新讀取 controls");
        if(!target.Current.IsEnabled) throw new Exception("元件目前未啟用");
        var id=Id(target);
        Check(q,h,true);
        switch(q.op) {
            case "invoke":
                var button=Pattern<InvokePattern>(target,InvokePattern.Pattern);
                if(button==null) throw new Exception("元件不提供按鈕動作，請查看元件類型或視窗截圖");
                button.Invoke(); break;
            case "set_value":
                var field=Pattern<ValuePattern>(target,ValuePattern.Pattern);
                if(field==null || field.Current.IsReadOnly || q.text==null) throw new Exception("請選擇可編輯的欄位並填寫 text");
                field.SetValue(q.text); break;
            case "toggle": ((TogglePattern)target.GetCurrentPattern(TogglePattern.Pattern)).Toggle(); break;
            case "select": ((SelectionItemPattern)target.GetCurrentPattern(SelectionItemPattern.Pattern)).Select(); break;
            case "expand": ((ExpandCollapsePattern)target.GetCurrentPattern(ExpandCollapsePattern.Pattern)).Expand(); break;
            case "collapse": ((ExpandCollapsePattern)target.GetCurrentPattern(ExpandCollapsePattern.Pattern)).Collapse(); break;
            default: throw new Exception("請確認控制元件動作");
        }
        return new {element=id};
    }
    [MTAThread] public static void Main() {
        SetThreadDpiAwarenessContext(new IntPtr(-4));
        using(var input=new StreamReader(Console.OpenStandardInput(),new UTF8Encoding(false)))
        using(var output=new BinaryWriter(Console.OpenStandardOutput())) {
            string line;
            while((line=input.ReadLine())!=null) {
                byte[] pixels=null; string json;
                try { json=Json.Serialize(Run(Json.Deserialize<Request>(line),out pixels)); }
                catch(Exception e) { pixels=null; json=Json.Serialize(new {error=e.GetBaseException().Message}); }
                var data=Encoding.UTF8.GetBytes(json);
                output.Write(data.Length);output.Write(data);
                if(pixels!=null) output.Write(pixels);
                output.Flush();
            }
        }
    }
}
