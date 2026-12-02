YuNet face detector (face_detection_yunet_2023mar.onnx), from OpenCV Zoo:
https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet
MIT licence (LICENSE, Shiqi Yu). Used by ../face_track.py ("Look at me").

Changed from the original: the input's height and width (and the outputs' anchor
count) are symbolic instead of fixed 640x640, so onnxruntime can run it at 320x256
like OpenCV's FaceDetectorYN does. The weights are unchanged.
