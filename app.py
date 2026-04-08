import sqlite3
import logging
from datetime import datetime, timedelta
from flask import Flask, request, jsonify, g
from flask_cors import CORS
import os
import threading
from contextlib import contextmanager

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize Flask app
app = Flask(__name__)
CORS(app)

# Database configuration
DATABASE = 'study_planner.db'

# Global lock for timer operations to prevent race conditions
timer_lock = threading.Lock()

def get_db():
    """Get database connection with thread-safe settings"""
    db = getattr(g, '_database', None)
    if db is None:
        db = g._database = sqlite3.connect(DATABASE, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')  # Better concurrency
    return db

@app.teardown_appcontext
def close_connection(exception):
    """Close database connection"""
    db = getattr(g, '_database', None)
    if db is not None:
        db.close()

def init_db():
    """Initialize database with complete schema and indexes"""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            
            # Create tasks table
            cursor.execute('''
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    completed INTEGER DEFAULT 0,
                    start_time TEXT NULL,
                    time_spent INTEGER DEFAULT 0,
                    last_active TEXT NULL
                )
            ''')
            
            # Add missing columns safely
            cursor.execute("PRAGMA table_info(tasks)")
            existing_columns = {column[1] for column in cursor.fetchall()}
            
            if 'start_time' not in existing_columns:
                cursor.execute('ALTER TABLE tasks ADD COLUMN start_time TEXT NULL')
                logger.info("Added start_time column")
            
            if 'time_spent' not in existing_columns:
                cursor.execute('ALTER TABLE tasks ADD COLUMN time_spent INTEGER DEFAULT 0')
                logger.info("Added time_spent column")
            
            if 'last_active' not in existing_columns:
                cursor.execute('ALTER TABLE tasks ADD COLUMN last_active TEXT NULL')
                logger.info("Added last_active column")
            
            # Create indexes for performance
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_last_active ON tasks(last_active)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_completed ON tasks(completed)')
            cursor.execute('CREATE INDEX IF NOT EXISTS idx_start_time ON tasks(start_time)')
            
            conn.commit()
            logger.info("Database initialized successfully")
    except Exception as e:
        logger.error(f"Failed to initialize database: {str(e)}")
        raise

def task_row_to_dict(row):
    """Convert database row to task dictionary safely"""
    if not row:
        return None
    
    return {
        'id': row['id'],
        'text': row['text'],
        'completed': bool(row['completed']),
        'start_time': row['start_time'] if row['start_time'] else None,
        'time_spent': row['time_spent'] if row['time_spent'] is not None else 0,
        'last_active': row['last_active'] if row['last_active'] else None
    }

# ==================== TASK CRUD ENDPOINTS ====================

@app.route('/tasks', methods=['GET'])
def get_tasks():
    """Return all tasks with complete fields"""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute('''
                SELECT id, text, completed, start_time, time_spent, last_active 
                FROM tasks 
                ORDER BY id DESC
            ''')
            rows = cursor.fetchall()
            tasks = [task_row_to_dict(row) for row in rows]
            return jsonify(tasks)
    except sqlite3.Error as e:
        logger.error(f"Database error: {str(e)}")
        return jsonify({'error': 'Database error occurred'}), 500
    except Exception as e:
        logger.error(f"Unexpected error: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

@app.route('/add', methods=['POST'])
def add_task():
    """Add new task with sanitized text"""
    try:
        data = request.get_json()
        if not data or 'text' not in data:
            return jsonify({'error': 'Task text is required'}), 400
        
        text = data['text'].strip()
        if not text:
            return jsonify({'error': 'Task text cannot be empty'}), 400
        
        if len(text) > 500:
            return jsonify({'error': 'Task text too long (max 500 chars)'}), 400
        
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute(
                'INSERT INTO tasks (text, completed, start_time, time_spent, last_active) VALUES (?, 0, NULL, 0, NULL)',
                (text,)
            )
            task_id = cursor.lastrowid
            conn.commit()
            
            cursor.execute('''
                SELECT id, text, completed, start_time, time_spent, last_active 
                FROM tasks WHERE id = ?
            ''', (task_id,))
            new_task = cursor.fetchone()
            
            logger.info(f"Task added: ID={task_id}")
            return jsonify(task_row_to_dict(new_task)), 201
            
    except sqlite3.Error as e:
        logger.error(f"Database error adding task: {str(e)}")
        return jsonify({'error': 'Database error occurred'}), 500
    except Exception as e:
        logger.error(f"Unexpected error adding task: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

@app.route('/tasks/<int:task_id>', methods=['PATCH'])
def update_task(task_id):
    """Update task completion status"""
    try:
        data = request.get_json()
        if not data:
            return jsonify({'error': 'Invalid request body'}), 400
        
        completed = data.get('completed')
        if completed is None:
            return jsonify({'error': 'Completed status is required'}), 400
        
        if not isinstance(completed, bool):
            return jsonify({'error': 'Completed status must be a boolean'}), 400
        
        with get_db() as conn:
            cursor = conn.cursor()
            
            # Check if task exists
            cursor.execute('SELECT id FROM tasks WHERE id = ?', (task_id,))
            if not cursor.fetchone():
                return jsonify({'error': 'Task not found'}), 404
            
            # Update completion status
            cursor.execute('UPDATE tasks SET completed = ? WHERE id = ?', (1 if completed else 0, task_id))
            conn.commit()
            
            # Return updated task
            cursor.execute('''
                SELECT id, text, completed, start_time, time_spent, last_active 
                FROM tasks WHERE id = ?
            ''', (task_id,))
            updated_task = cursor.fetchone()
            
            return jsonify(task_row_to_dict(updated_task)), 200
            
    except sqlite3.Error as e:
        logger.error(f"Database error updating task {task_id}: {str(e)}")
        return jsonify({'error': 'Database error occurred'}), 500
    except Exception as e:
        logger.error(f"Unexpected error updating task {task_id}: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

@app.route('/tasks/<int:task_id>', methods=['DELETE'])
def delete_task(task_id):
    """Delete a task"""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            
            cursor.execute('SELECT id FROM tasks WHERE id = ?', (task_id,))
            if not cursor.fetchone():
                return jsonify({'error': 'Task not found'}), 404
            
            cursor.execute('DELETE FROM tasks WHERE id = ?', (task_id,))
            conn.commit()
            
            logger.info(f"Task {task_id} deleted")
            return jsonify({'message': 'Task deleted successfully'}), 200
            
    except sqlite3.Error as e:
        logger.error(f"Database error deleting task {task_id}: {str(e)}")
        return jsonify({'error': 'Database error occurred'}), 500
    except Exception as e:
        logger.error(f"Unexpected error deleting task {task_id}: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

# ==================== TIMER ENDPOINTS ====================

@app.route('/start/<int:task_id>', methods=['POST'])
def start_timer(task_id):
    """Start timer for a task with thread-safe locking"""
    with timer_lock:
        try:
            with get_db() as conn:
                cursor = conn.cursor()
                
                # Check if task exists and get current status
                cursor.execute('SELECT id, start_time, completed FROM tasks WHERE id = ?', (task_id,))
                task = cursor.fetchone()
                
                if not task:
                    return jsonify({'error': 'Task not found'}), 404
                
                if task['completed']:
                    return jsonify({'error': 'Cannot start timer for completed task'}), 400
                
                if task['start_time']:
                    return jsonify({'error': 'Timer already running for this task'}), 400
                
                # Set start_time to UTC ISO format with Z suffix
                current_time = datetime.utcnow().isoformat() + 'Z'
                cursor.execute('UPDATE tasks SET start_time = ? WHERE id = ?', (current_time, task_id))
                conn.commit()
                
                logger.info(f"Timer started for task {task_id}")
                return jsonify({
                    'message': 'Timer started',
                    'task_id': task_id,
                    'start_time': current_time
                }), 200
                
        except sqlite3.Error as e:
            logger.error(f"Database error starting timer: {str(e)}")
            return jsonify({'error': 'Database error occurred'}), 500
        except Exception as e:
            logger.error(f"Unexpected error starting timer: {str(e)}")
            return jsonify({'error': 'Internal server error'}), 500

@app.route('/stop/<int:task_id>', methods=['POST'])
def stop_timer(task_id):
    """Stop timer with thread-safe locking and validation"""
    with timer_lock:
        try:
            with get_db() as conn:
                cursor = conn.cursor()
                
                # Get task with timer data
                cursor.execute('SELECT id, start_time, time_spent, completed FROM tasks WHERE id = ?', (task_id,))
                task = cursor.fetchone()
                
                if not task:
                    return jsonify({'error': 'Task not found'}), 404
                
                if not task['start_time']:
                    return jsonify({'error': 'Timer not running for this task'}), 400
                
                # Parse start time (handle both with and without Z)
                start_time_str = task['start_time'].replace('Z', '+00:00')
                start_time = datetime.fromisoformat(start_time_str)
                end_time = datetime.utcnow()
                
                # Calculate time difference
                time_diff_seconds = int((end_time - start_time).total_seconds())
                
                # Ignore sessions shorter than 2 seconds (debounce protection)
                if time_diff_seconds < 2:
                    # Reset timer without adding time
                    cursor.execute('UPDATE tasks SET start_time = NULL WHERE id = ?', (task_id,))
                    conn.commit()
                    logger.info(f"Timer stopped for task {task_id}: session too short ({time_diff_seconds}s)")
                    return jsonify({
                        'message': 'Timer stopped (session too short)',
                        'task_id': task_id,
                        'time_spent_seconds': task['time_spent'] or 0,
                        'time_spent_formatted': format_time(task['time_spent'] or 0),
                        'session_duration_seconds': 0,
                        'session_duration_formatted': '0:00',
                        'last_active': None
                    }), 200
                
                # Calculate new total time
                current_time_spent = task['time_spent'] if task['time_spent'] is not None else 0
                new_total_time = current_time_spent + time_diff_seconds
                
                # Get today's date (UTC)
                today_date = datetime.utcnow().date().isoformat()
                
                # Update task atomically
                cursor.execute('''
                    UPDATE tasks 
                    SET start_time = NULL, 
                        time_spent = ?, 
                        last_active = ? 
                    WHERE id = ? AND start_time IS NOT NULL
                ''', (new_total_time, today_date, task_id))
                conn.commit()
                
                logger.info(f"Timer stopped for task {task_id}: +{time_diff_seconds}s, Total: {new_total_time}s")
                
                return jsonify({
                    'message': 'Timer stopped successfully',
                    'task_id': task_id,
                    'time_spent_seconds': new_total_time,
                    'time_spent_formatted': format_time(new_total_time),
                    'session_duration_seconds': time_diff_seconds,
                    'session_duration_formatted': format_time(time_diff_seconds),
                    'last_active': today_date
                }), 200
                
        except sqlite3.Error as e:
            logger.error(f"Database error stopping timer: {str(e)}")
            return jsonify({'error': 'Database error occurred'}), 500
        except Exception as e:
            logger.error(f"Unexpected error stopping timer: {str(e)}")
            return jsonify({'error': 'Internal server error'}), 500

def format_time(seconds):
    """Format seconds to HH:MM:SS"""
    hours = seconds // 3600
    minutes = (seconds % 3600) // 60
    secs = seconds % 60
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"

# ==================== STREAK ENDPOINTS ====================

@app.route('/streak/stats', methods=['GET'])
def get_streak_stats():
    """Get comprehensive streak statistics"""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            
            # Get unique last_active dates
            cursor.execute('SELECT DISTINCT last_active FROM tasks WHERE last_active IS NOT NULL')
            rows = cursor.fetchall()
            
            if not rows:
                return jsonify({
                    'total_study_days': 0,
                    'current_streak': 0,
                    'longest_streak': 0,
                    'last_active_date': None,
                    'tasks_with_streak': 0,
                    'streak_per_task': []
                }), 200
            
            # Parse and validate dates
            date_set = set()
            for row in rows:
                try:
                    date_str = row['last_active']
                    if date_str:
                        date_set.add(datetime.strptime(date_str, '%Y-%m-%d').date())
                except ValueError:
                    logger.warning(f"Invalid date format: {date_str}")
                    continue
            
            if not date_set:
                return jsonify({
                    'total_study_days': 0,
                    'current_streak': 0,
                    'longest_streak': 0,
                    'last_active_date': None,
                    'tasks_with_streak': 0,
                    'streak_per_task': []
                }), 200
            
            sorted_dates = sorted(date_set)
            total_study_days = len(sorted_dates)
            last_active_date = max(sorted_dates).isoformat()
            
            # Calculate current streak (consecutive days ending today)
            today = datetime.utcnow().date()
            current_streak = 0
            check_date = today
            
            while check_date in date_set:
                current_streak += 1
                check_date -= timedelta(days=1)
            
            # Calculate longest streak
            longest_streak = 0
            if len(sorted_dates) > 0:
                current_run = 1
                for i in range(1, len(sorted_dates)):
                    day_diff = (sorted_dates[i] - sorted_dates[i-1]).days
                    if day_diff == 1:
                        current_run += 1
                    else:
                        longest_streak = max(longest_streak, current_run)
                        current_run = 1
                longest_streak = max(longest_streak, current_run)
            
            # Get streak per task
            cursor.execute('''
                SELECT id, text, last_active, COUNT(*) as session_count 
                FROM tasks 
                WHERE last_active IS NOT NULL 
                GROUP BY id, text, last_active
                ORDER BY last_active DESC
            ''')
            task_sessions = cursor.fetchall()
            
            task_streak_dict = {}
            for row in task_sessions:
                task_id = row['id']
                if task_id not in task_streak_dict:
                    task_streak_dict[task_id] = {
                        'id': task_id,
                        'text': row['text'],
                        'last_active': row['last_active'],
                        'total_sessions': 0,
                        'unique_days': set()
                    }
                task_streak_dict[task_id]['total_sessions'] += row['session_count']
                task_streak_dict[task_id]['unique_days'].add(row['last_active'])
            
            streak_per_task = []
            for task_data in task_streak_dict.values():
                streak_per_task.append({
                    'id': task_data['id'],
                    'text': task_data['text'],
                    'last_active': task_data['last_active'],
                    'total_sessions': task_data['total_sessions'],
                    'unique_study_days': len(task_data['unique_days'])
                })
            
            return jsonify({
                'total_study_days': total_study_days,
                'current_streak': current_streak,
                'longest_streak': longest_streak,
                'last_active_date': last_active_date,
                'tasks_with_streak': len(streak_per_task),
                'streak_per_task': streak_per_task
            }), 200
            
    except sqlite3.Error as e:
        logger.error(f"Database error in streak stats: {str(e)}")
        return jsonify({'error': 'Database error occurred'}), 500
    except Exception as e:
        logger.error(f"Unexpected error in streak stats: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

# ==================== WEEKLY SCHEDULE ENDPOINT ====================

@app.route('/weekly-schedule', methods=['GET'])
def weekly_schedule():
    """Generate intelligent weekly study schedule"""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            
            # Get all incomplete tasks
            cursor.execute('SELECT id, text, time_spent FROM tasks WHERE completed = 0 ORDER BY id')
            tasks = cursor.fetchall()
            
            days = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']
            
            if not tasks:
                return jsonify({day: [] for day in days}), 200
            
            # Priority detection
            priority_keywords = {
                'critical': ['exam', 'deadline', 'urgent', 'critical', 'final', 'thesis'],
                'high': ['project', 'assignment', 'presentation', 'important', 'report'],
                'medium': ['read', 'chapter', 'review', 'practice', 'exercise'],
                'low': ['watch', 'optional', 'light', 'casual']
            }
            
            def get_priority(text):
                text_lower = text.lower()
                for priority, keywords in priority_keywords.items():
                    for keyword in keywords:
                        if keyword in text_lower:
                            return priority
                return 'medium'
            
            priority_hours = {
                'critical': 3.0,
                'high': 2.0,
                'medium': 1.5,
                'low': 1.0
            }
            
            # Prepare tasks with remaining hours
            scheduled_tasks = []
            for task in tasks:
                priority = get_priority(task['text'])
                base_hours = priority_hours[priority]
                spent_hours = (task['time_spent'] or 0) / 3600
                remaining = max(0.5, min(base_hours, base_hours - spent_hours))
                
                scheduled_tasks.append({
                    'task': task['text'],
                    'priority': priority,
                    'hours': round(remaining, 1)
                })
            
            # Sort by priority
            priority_order = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}
            scheduled_tasks.sort(key=lambda x: priority_order[x['priority']])
            
            # Day capacities (realistic limits)
            day_capacity = {
                'Monday': 4.0,
                'Tuesday': 4.0,
                'Wednesday': 4.0,
                'Thursday': 4.0,
                'Friday': 3.0,
                'Saturday': 2.0,
                'Sunday': 1.5
            }
            
            schedule = {day: [] for day in days}
            day_load = {day: 0.0 for day in days}
            
            # Distribute tasks
            for task in scheduled_tasks:
                task_hours = task['hours']
                assigned = False
                
                # Try to fit into best available day
                for day in days:
                    if day_load[day] + task_hours <= day_capacity[day]:
                        schedule[day].append({
                            'task': task['task'],
                            'hours': task_hours
                        })
                        day_load[day] += task_hours
                        assigned = True
                        break
                
                # If doesn't fit, split across multiple days
                if not assigned:
                    remaining_hours = task_hours
                    for day in days:
                        if remaining_hours <= 0:
                            break
                        available = day_capacity[day] - day_load[day]
                        if available > 0:
                            allocated = min(remaining_hours, available)
                            schedule[day].append({
                                'task': task['task'] + (' (continued)' if allocated < task_hours else ''),
                                'hours': round(allocated, 1)
                            })
                            day_load[day] += allocated
                            remaining_hours -= allocated
            
            return jsonify(schedule), 200
            
    except sqlite3.Error as e:
        logger.error(f"Database error generating schedule: {str(e)}")
        return jsonify({'error': 'Database error occurred'}), 500
    except Exception as e:
        logger.error(f"Unexpected error generating schedule: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

# ==================== STATS ENDPOINT ====================

@app.route('/stats', methods=['GET'])
def get_stats():
    """Get overall statistics"""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            
            # Total time
            cursor.execute('SELECT COALESCE(SUM(time_spent), 0) as total FROM tasks')
            total_time = cursor.fetchone()['total']
            
            # Completed time
            cursor.execute('SELECT COALESCE(SUM(time_spent), 0) as completed FROM tasks WHERE completed = 1')
            completed_time = cursor.fetchone()['completed']
            
            # Task counts
            cursor.execute('SELECT COUNT(*) as total FROM tasks')
            total_tasks = cursor.fetchone()['total']
            
            cursor.execute('SELECT COUNT(*) as completed FROM tasks WHERE completed = 1')
            completed_tasks = cursor.fetchone()['completed']
            
            # Completion rate
            completion_rate = round((completed_tasks / total_tasks * 100) if total_tasks > 0 else 0, 2)
            
            return jsonify({
                'total_tasks': total_tasks,
                'completed_tasks': completed_tasks,
                'total_time_seconds': total_time,
                'total_time_formatted': format_time(total_time),
                'completed_time_seconds': completed_time,
                'completion_rate': completion_rate
            }), 200
            
    except sqlite3.Error as e:
        logger.error(f"Database error getting stats: {str(e)}")
        return jsonify({'error': 'Database error occurred'}), 500
    except Exception as e:
        logger.error(f"Unexpected error getting stats: {str(e)}")
        return jsonify({'error': 'Internal server error'}), 500

# ==================== HEALTH CHECK ====================

@app.route('/health', methods=['GET'])
def health_check():
    """Health check endpoint"""
    try:
        with get_db() as conn:
            cursor = conn.cursor()
            cursor.execute('SELECT 1')
            cursor.fetchone()
        
        return jsonify({
            'status': 'healthy',
            'timestamp': datetime.utcnow().isoformat() + 'Z',
            'database': 'connected'
        }), 200
    except Exception as e:
        return jsonify({
            'status': 'unhealthy',
            'error': str(e),
            'timestamp': datetime.utcnow().isoformat() + 'Z'
        }), 500

# ==================== INITIALIZATION ====================

if __name__ == '__main__':
    with app.app_context():
        init_db()
    
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False, threaded=True)