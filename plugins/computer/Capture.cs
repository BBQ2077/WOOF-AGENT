using System;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.WindowsRuntime;
using System.Threading;
using Windows.Graphics.Capture;
using Windows.Graphics.DirectX;
using Windows.Graphics.DirectX.Direct3D11;
using Windows.Graphics.Imaging;

// 只擷取指定視窗的圖層，不從桌面裁一塊代替。
static class Capture {
    [ComImport, Guid("3628E81B-3CAC-4C60-B7F4-23CE0E0C3356"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface Factory { IntPtr CreateForWindow(IntPtr window, ref Guid iid); }
    [DllImport("d3d11.dll")]
    static extern int D3D11CreateDevice(IntPtr adapter, int driver, IntPtr software, uint flags,
        IntPtr levels, uint count, uint version, out IntPtr device, out uint level, IntPtr context);
    [DllImport("d3d11.dll")]
    static extern int CreateDirect3D11DeviceFromDXGIDevice(IntPtr dxgi, out IntPtr device);

    static IDirect3DDevice Device() {
        IntPtr d = IntPtr.Zero, dx = IntPtr.Zero, rt = IntPtr.Zero;
        try {
            uint level;
            Marshal.ThrowExceptionForHR(D3D11CreateDevice(IntPtr.Zero, 1, IntPtr.Zero, 32,
                IntPtr.Zero, 0, 7, out d, out level, IntPtr.Zero));
            var id = new Guid("54EC77FA-1377-44E6-8C32-88FD5F44C84C");
            Marshal.ThrowExceptionForHR(Marshal.QueryInterface(d, ref id, out dx));
            Marshal.ThrowExceptionForHR(CreateDirect3D11DeviceFromDXGIDevice(dx, out rt));
            return (IDirect3DDevice)Marshal.GetObjectForIUnknown(rt);
        } finally {
            if (rt != IntPtr.Zero) Marshal.Release(rt);
            if (dx != IntPtr.Zero) Marshal.Release(dx);
            if (d != IntPtr.Zero) Marshal.Release(d);
        }
    }
    public static byte[] Read(IntPtr hwnd, out int width, out int height) {
        var factory = (Factory)WindowsRuntimeMarshal.GetActivationFactory(typeof(GraphicsCaptureItem));
        var iid = new Guid("79C3F95B-31F7-4EC2-A464-632EF5D30760");
        var p = factory.CreateForWindow(hwnd, ref iid);
        GraphicsCaptureItem item;
        try { item = (GraphicsCaptureItem)Marshal.GetObjectForIUnknown(p); }
        finally { Marshal.Release(p); }
        var size = item.Size;
        width = size.Width; height = size.Height;
        if (width < 1 || height < 1 || (long)width*height > 40000000) throw new Exception("請調整視窗大小");
        using (var device = Device())
        using (var pool = Direct3D11CaptureFramePool.CreateFreeThreaded(device, DirectXPixelFormat.B8G8R8A8UIntNormalized, 2, size))
        using (var session = pool.CreateCaptureSession(item)) {
            session.StartCapture();
            for (int i = 0; i < 150; i++) {
                using (var frame = pool.TryGetNextFrame()) {
                    if (frame == null) { Thread.Sleep(10); continue; }
                    if (frame.ContentSize.Width != width || frame.ContentSize.Height != height)
                        throw new Exception("視窗大小改變，請重新截圖");
                    var copy = SoftwareBitmap.CreateCopyFromSurfaceAsync(frame.Surface);
                    while (copy.Status == Windows.Foundation.AsyncStatus.Started) Thread.Sleep(2);
                    using (var bmp = copy.GetResults()) {
                        var data = new byte[checked(width*height*4)];
                        var buf = new Windows.Storage.Streams.Buffer((uint)data.Length);
                        bmp.CopyToBuffer(buf);
                        using(var reader = Windows.Storage.Streams.DataReader.FromBuffer(buf)) reader.ReadBytes(data);
                        return data;
                    }
                }
            }
        }
        throw new Exception("等不到視窗畫面，請確認視窗狀態");
    }
}
