from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from pathlib import Path
import subprocess
import os
import time
from vidaio_subnet_core import CONFIG
import re
from typing import Any, Optional
from services.miner_utilities.redis_utils import schedule_file_deletion
from services.miner_utilities.request_audit import append_audit_log, ffprobe_video, url_host
from vidaio_subnet_core.utilities import storage_client, download_video
from loguru import logger
import traceback

app = FastAPI()

class UpscaleRequest(BaseModel):
    payload_url: str
    task_type: str
    request_id: Optional[str] = None
    validator_uid: Optional[int] = None
    validator_hotkey: Optional[str] = None
    

def get_frame_rate(input_file: Path) -> float:
    """
    Extracts the frame rate of the input video using FFmpeg.

    Args:
        input_file (Path): The path to the video file.

    Returns:
        float: The frame rate of the video.
    """
    frame_rate_command = [
        "ffmpeg",
        "-i", str(input_file),
        "-hide_banner"
    ]
    process = subprocess.run(frame_rate_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    output = process.stderr  # Frame rate is usually in stderr

    # Extract frame rate using regex
    match = re.search(r"(\d+(?:\.\d+)?) fps", output)
    if match:
        return float(match.group(1))
    else:
        raise HTTPException(status_code=500, detail="Unable to determine frame rate of the video.")


def upscale_video(payload_video_path: str, task_type: str) -> tuple[str, dict[str, Any]]:
    """
    Upscales a video using the video2x tool and returns the full paths of the upscaled video and the converted mp4 file.

    Args:
        payload_video_path (str): The path to the video to upscale.
        task_type (str): The type of upscaling task to perform.

    Returns:
        tuple[str, dict[str, Any]]: The upscaled video path and collected stage metrics.
    """
    try:
        input_file = Path(payload_video_path)
        metrics: dict[str, Any] = {}

        scale_factor = "2"

        if task_type == "SD24K":
            scale_factor = "4"
        metrics["scale_factor"] = scale_factor

        # Validate input file
        if not input_file.exists() or not input_file.is_file():
            raise HTTPException(status_code=400, detail="Input file does not exist or is not a valid file.")

        # Get the frame rate of the video
        frame_rate = get_frame_rate(input_file)
        metrics["input_frame_rate"] = frame_rate
        print(f"Frame rate detected: {frame_rate} fps")

        # Calculate the duration to duplicate 2 frames
        stop_duration = 2 / frame_rate

        # Generate output file paths
        output_file_with_extra_frames = input_file.with_name(f"{input_file.stem}_extra_frames.mp4")
        output_file_upscaled = input_file.with_name(f"{input_file.stem}_upscaled.mp4")

        # Step 1: Duplicate the last frame two times
        print("Step 1: Duplicating the last frame two times...")
        start_time = time.time()

        duplicate_last_frame_command = [
            "ffmpeg",
            "-i", str(input_file),
            "-vf", f"tpad=stop_mode=clone:stop_duration={stop_duration}",
            "-c:v", "libx264",
            "-crf", "28",
            "-preset", "ultrafast",
            str(output_file_with_extra_frames)
        ]

        duplicate_last_frame_process = subprocess.run(
            duplicate_last_frame_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )

        elapsed_time = time.time() - start_time
        metrics["step1_seconds"] = round(elapsed_time, 2)
        if duplicate_last_frame_process.returncode != 0:
            print(f"Duplicating frames failed: {duplicate_last_frame_process.stderr.strip()}")
            raise HTTPException(status_code=500, detail=f"Duplicating frames failed: {duplicate_last_frame_process.stderr.strip()}")
        if not output_file_with_extra_frames.exists():
            print("MP4 video file with extra frames was not created.")
            raise HTTPException(status_code=500, detail="MP4 video file with extra frames was not created.")
        print(f"Step 1 completed in {elapsed_time:.2f} seconds. File with extra frames: {output_file_with_extra_frames}")

        # Step 2: Upscale video using video2x
        print("Step 2: Upscaling video using video2x...")
        start_time = time.time()
        video2x_command = [
            "video2x",
            "-d", "1",
            "-i", str(output_file_with_extra_frames),
            "-o", str(output_file_upscaled),
            "-p", "realesrgan",               
            "-s", scale_factor,               
            "-c", "libx265",                  
            "-e", "preset=medium",              
            "-e", "crf=20",                   
            "-e", "profile=main",             
            "-e", "pix_fmt=yuv420p",          
            "-e", "sar=1:1",                  
            "-e", "color_primaries=bt709",    
            "-e", "color_trc=bt709",
            "-e", "colorspace=bt709",
            "-e", "movflags=+faststart",
        ]
        metrics["video2x_device"] = "1"
        metrics["encoder"] = "libx265"
        video2x_process = subprocess.run(video2x_command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        elapsed_time = time.time() - start_time
        metrics["step2_seconds"] = round(elapsed_time, 2)
        if video2x_process.returncode != 0:
            print(f"Upscaling failed: {video2x_process.stderr.strip()}")
            raise HTTPException(status_code=500, detail=f"Upscaling failed: {video2x_process.stderr.strip()}")
        if not output_file_upscaled.exists():
            print("Upscaled MP4 video file was not created.")
            raise HTTPException(status_code=500, detail="Upscaled MP4 video file was not created.")
        print(f"Step 2 completed in {elapsed_time:.2f} seconds. Upscaled MP4 file: {output_file_upscaled}")

        # Cleanup intermediate files if needed
        if output_file_with_extra_frames.exists():
            output_file_with_extra_frames.unlink()
            print(f"Intermediate file {output_file_with_extra_frames} deleted.")
            
        if input_file.exists():
            input_file.unlink()
            print(f"Original file {input_file} deleted.")
        
        print(f"Returning from FastAPI: {output_file_upscaled}")
        metrics["output_video"] = ffprobe_video(output_file_upscaled)
        return str(output_file_upscaled), metrics
    except Exception as e:
        print(f"Error: {str(e)}")
        raise HTTPException(status_code=500, detail=f"Error: {str(e)}")

@app.post("/upscale-video")
async def video_upscaler(request: UpscaleRequest):
    request_start = time.time()
    request_id = request.request_id or f"upscale-{int(request_start * 1000)}"
    payload_host = url_host(request.payload_url)
    input_video = {}
    stage_metrics: dict[str, Any] = {}
    download_seconds = None
    upload_seconds = None
    stage = "received"

    append_audit_log(
        "upscaler_request_received",
        component="upscaler",
        request_id=request_id,
        validator_uid=request.validator_uid,
        validator_hotkey=request.validator_hotkey,
        task_type=request.task_type,
        payload_host=payload_host,
    )

    try:
        payload_url = request.payload_url
        task_type = request.task_type

        logger.info("📻 Downloading video....")
        stage = "download"
        download_start = time.time()
        payload_video_path: str = await download_video(payload_url)
        download_seconds = round(time.time() - download_start, 2)
        input_video = ffprobe_video(payload_video_path)
        logger.info(f"Download video finished, Path: {payload_video_path}")

        stage = "process"
        processed_video_path, stage_metrics = upscale_video(payload_video_path, task_type)
        processed_video_name = Path(processed_video_path).name

        logger.info(f"Processed video path: {processed_video_path}, video name: {processed_video_name}")

        if processed_video_path is not None:
            object_name: str = processed_video_name
            
            stage = "upload"
            upload_start = time.time()
            await storage_client.upload_file(object_name, processed_video_path)
            upload_seconds = round(time.time() - upload_start, 2)
            logger.info("Video uploaded successfully.")
            
            # Delete the local file since we've already uploaded it to MinIO
            if os.path.exists(processed_video_path):
                os.remove(processed_video_path)
                logger.info(f"{processed_video_path} has been deleted.")
            else:
                logger.info(f"{processed_video_path} does not exist.")
                
            sharing_link: str | None = await storage_client.get_presigned_url(object_name)
            if not sharing_link:
                append_audit_log(
                    "upscaler_request_failed",
                    component="upscaler",
                    request_id=request_id,
                    validator_uid=request.validator_uid,
                    validator_hotkey=request.validator_hotkey,
                    task_type=task_type,
                    payload_host=payload_host,
                    stage="presigned_url",
                    elapsed_seconds=round(time.time() - request_start, 2),
                    download_seconds=download_seconds,
                    upload_seconds=upload_seconds,
                    input_video=input_video,
                    output_video=stage_metrics.get("output_video"),
                    input_frame_rate=stage_metrics.get("input_frame_rate"),
                    step1_seconds=stage_metrics.get("step1_seconds"),
                    step2_seconds=stage_metrics.get("step2_seconds"),
                    scale_factor=stage_metrics.get("scale_factor"),
                    encoder=stage_metrics.get("encoder"),
                    video2x_device=stage_metrics.get("video2x_device"),
                    error_type="MissingPresignedUrl",
                    error="storage_client.get_presigned_url returned None",
                )
                logger.error("Upload failed")
                return {"uploaded_video_url": None}
            
            # Schedule the file for deletion after 10 minutes (600 seconds)
            deletion_scheduled = schedule_file_deletion(object_name)
            if deletion_scheduled:
                logger.info(f"Scheduled deletion of {object_name} after 10 minutes")
            else:
                logger.warning(f"Failed to schedule deletion of {object_name}")
            
            logger.info(f"Public download link: {sharing_link}")  
            append_audit_log(
                "upscaler_request_completed",
                component="upscaler",
                request_id=request_id,
                validator_uid=request.validator_uid,
                validator_hotkey=request.validator_hotkey,
                task_type=task_type,
                payload_host=payload_host,
                output_host=url_host(sharing_link),
                elapsed_seconds=round(time.time() - request_start, 2),
                download_seconds=download_seconds,
                upload_seconds=upload_seconds,
                input_video=input_video,
                output_video=stage_metrics.get("output_video"),
                input_frame_rate=stage_metrics.get("input_frame_rate"),
                step1_seconds=stage_metrics.get("step1_seconds"),
                step2_seconds=stage_metrics.get("step2_seconds"),
                scale_factor=stage_metrics.get("scale_factor"),
                encoder=stage_metrics.get("encoder"),
                video2x_device=stage_metrics.get("video2x_device"),
            )

            return {"uploaded_video_url": sharing_link}

    except Exception as e:
        error_message = getattr(e, "detail", None) or str(e)
        append_audit_log(
            "upscaler_request_failed",
            component="upscaler",
            request_id=request_id,
            validator_uid=request.validator_uid,
            validator_hotkey=request.validator_hotkey,
            task_type=request.task_type,
            payload_host=payload_host,
            stage=stage,
            elapsed_seconds=round(time.time() - request_start, 2),
            download_seconds=download_seconds,
            upload_seconds=upload_seconds,
            input_video=input_video,
            output_video=stage_metrics.get("output_video"),
            input_frame_rate=stage_metrics.get("input_frame_rate"),
            step1_seconds=stage_metrics.get("step1_seconds"),
            step2_seconds=stage_metrics.get("step2_seconds"),
            scale_factor=stage_metrics.get("scale_factor"),
            encoder=stage_metrics.get("encoder"),
            video2x_device=stage_metrics.get("video2x_device"),
            error_type=type(e).__name__,
            error=error_message,
        )
        logger.error(f"Failed to process upscaling request: {e}")
        traceback.print_exc()
        return {"uploaded_video_url": None}


if __name__ == "__main__":
    
    import uvicorn
    
    host = CONFIG.video_upscaler.host
    port = CONFIG.video_upscaler.port
    
    uvicorn.run(app, host=host, port=port)