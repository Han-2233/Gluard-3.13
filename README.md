# Gluard 3.13 源码

- Gluard-V2-3.13/app 包含后端、前端、多人跟踪和动作热量算法。重点看 core/crossing_tracker.py、core/gluard36/ 和 test_sequences313.py。服务器依赖见 app/requirements.txt，摄像头及接口配置需自行填写。
- Gluard-V2-3.13-本机测试 包含桌面入口 preview313.py、身份接续、界面与测试。
- Gluard-Camera 包含共享摄像头、动作、热量和记录模块。三个目录请保持并列。

## Windows 桌面端
使用 Python 3.12 x64 独立环境，在解压目录运行

    python -m pip install -r requirements-desktop.txt
    python Gluard-V2-3.13-本机测试/preview313.py --gpu

去掉 --gpu 为 CPU 模式。电脑摄像头可加 --pc。局域网凭据由 camera_vault.py 从本机 Windows 凭据管理器读取。USB 手机模式还需另配 ADB 与 scrcpy-server。

这是纯代码包，模型另放在 Gluard-V2-3.13/app/models_data 下，路径如下

    yolo11m-pose-960x544.onnx
    yolo11n-pose.onnx
    insightface/models/buffalo_l/det_10g.onnx
    insightface/models/buffalo_l/w600k_r50.onnx

不含运行环境、历史记录、数据库、实际密码和模型权重。
